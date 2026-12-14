#!/usr/bin/env python3
"""Ahorro de memoria del motor de música (ACE-Step) para Macs con poca RAM.

Problema medido: al arrancar, el motor carga el modelo en fp32 (~9,6 GB), sube todo a la GPU y DESPUÉS pasa el decoder a MLX (otros ~6 GB en fp32). Con la
copia PyTorch del decoder (que no se usa mientras MLX funciona) y la copia MLX a la vez, el pico llega a ~16-19 GB: en un Mac de 17 GB el sistema vuelca varios GB
al disco interno (memoria de apoyo) y se queda sin sitio. Y al final, para pasar el audio de la representación interna al sonido (VAE), el motor decodifica en
ventanas de 512 frames y se dispara otros ~5-6 GB. Seis cambios pequeños, sin pérdida de calidad audible, en el clon del motor:
  1. El decoder se pasa a MLX ANTES de subir el modelo a la GPU, y la copia PyTorch se va soltando tensor a tensor mientras se convierte.
  2. El decoder MLX se guarda en bf16. El modelo ya viene en bf16, así que cada valor cabe exacto (se comprueba tensor a tensor; si alguno no cupiera, ese
     tensor se queda en fp32). Las operaciones siguen calculando en fp32 (los pesos se promueven): la salida es idéntica bit a bit.
  3. Si el decoder no se pudo pasar antes, al terminar la carga normal se suelta igualmente la copia PyTorch.
  4. Si algo falla cuando ya se soltó parte de la copia PyTorch, la carga FALLA con un mensaje claro (nunca se genera música con un decoder a medias).
  5. El VAE decodifica en ventanas de 64 frames con 16 de solape en vez de 512/64. Medido: el campo receptivo del decoder es de ±8,3 frames, así que con 16 de
     solape el audio sale igual que al decodificar entero salvo redondeos de ~3e-6 (−109 dBFS, por debajo del suelo de 16 bits), y el pico baja de ~5,3 a ~2 GB.
     También suelta la caché de MLX y la de la GPU antes.
  6. En el Mac (MPS) las piezas de PyTorch (todo lo que no es el decoder) y el codificador de texto trabajan en bf16, la precisión nativa del modelo, en vez de
     fp32: la mitad de memoria (~2,8 GB menos mientras el motor está encendido) y el modelo se carga sin pasar por fp32. Solo si el decoder va a trabajar en MLX.
     Se vuelve a fp32 con CB_MPS_FP32=1.
Resultado: el pico de memoria al arrancar iguala al uso normal en vez de ~16-19 GB, y el uso normal y la decodificación final bajan unos GB más.

Es idempotente (marca «CB-AHORRO v4»), guarda una copia de cada original (*.cb-orig), comprueba que el código resultante compila ANTES de escribir y solo toca
el clon si TODAS las piezas encajan (si el motor cambió y no encajan, no toca nada). Si el clon lleva una versión anterior del parche, vuelve al original guardado
y pone la nueva. Se desactiva con CB_SIN_AHORRO=1 (el código parcheado lo respeta en tiempo de ejecución, así que no hace falta deshacerlo).

Uso:  python3 motor-ahorro.py [estado|aplicar|revertir]
"""
import os, sys, json, tempfile

MARCA = "CB-AHORRO v4"
ACE_DIR = os.environ.get("CB_ACE_DIR") or os.path.expanduser("~/IslandCrewAI/ACE-Step-1.5")
F_CONV = "acestep/models/mlx/dit_convert.py"
F_INIT = "acestep/core/generation/handler/mlx_dit_init.py"
F_LOAD = "acestep/core/generation/handler/init_service_loader.py"
F_ORQ = "acestep/core/generation/handler/init_service_orchestrator.py"
F_VAE = "acestep/core/generation/handler/mlx_vae_decode_native.py"

AYUDA_CONV = '''def _cb_ahorro_mx(mx, np_val):  # CB-AHORRO v4
    """Decoder en bf16 SIN pérdida: el modelo viene en bf16, así que cada valor es exacto (se comprueba tensor a tensor; si alguno no lo fuera, se queda en fp32).
    Las operaciones siguen calculando en fp32 (los pesos se promueven): la salida es idéntica bit a bit. Evalúa tensor a tensor: nunca hay dos copias grandes a la vez."""
    import os
    a = mx.array(np_val)
    if os.environ.get("CB_SIN_AHORRO") == "1" or np_val.dtype != np.float32:
        mx.eval(a)
        return a
    b = a.astype(mx.bfloat16)
    exacto = mx.array_equal(b.astype(mx.float32), a)
    mx.eval(b, exacto)
    return b if bool(exacto.item()) else a


def _cb_ahorro_soltar(decoder, clave):  # CB-AHORRO v4
    """Suelta el tensor PyTorch que ya se ha convertido (solo si el decoder está marcado para soltarse): así la copia fp32 y la de MLX no coexisten enteras."""
    if not getattr(decoder, "_cb_soltar", False):
        return
    try:
        p = decoder.get_parameter(clave)
    except AttributeError:  # es un buffer, no un parámetro
        return
    import torch
    p.data = torch.empty(0, dtype=p.dtype, device=p.device)


'''

AYUDA_INIT = '''def _cb_ahorro_liberar_decoder(modelo):  # CB-AHORRO v4
    """Con el decoder ya cargado en MLX, la copia PyTorch (~6 GB en fp32) no se usa mientras MLX funcione: se libera (si no se liberó ya al convertir). Nunca rompe la carga."""
    try:
        import os
        if os.environ.get("CB_SIN_AHORRO") == "1":
            return
        import gc
        import torch
        dec = getattr(modelo, "decoder", None)
        if dec is None:
            return
        liberado = 0
        for p in dec.parameters():
            n = p.numel() * p.element_size()
            if n:
                liberado += n
                p.data = torch.empty(0, dtype=p.dtype, device=p.device)
        if not liberado:
            return
        gc.collect()
        try:
            torch.mps.empty_cache()
        except Exception:  # noqa: BLE001
            pass
        logger.info(f"[CB-AHORRO] Copia PyTorch del decoder liberada: {liberado / 1e9:.1f} GB (el decoder trabaja en MLX).")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[CB-AHORRO] No pude liberar la copia PyTorch del decoder (no es grave): {exc}")


'''

METODO_INIT = '''    def _cb_precargar_mlx_dit(self, device):  # CB-AHORRO v4
        """Convierte el decoder a MLX (bf16 sin pérdida) ANTES de subir el modelo a la GPU y va soltando la copia PyTorch mientras convierte: el pico de memoria al
        arrancar baja de ~16-19 GB a ~10 GB. Si algo falla antes de soltar nada, no cambia nada y se sigue como siempre; si falla a medias, la carga falla con un mensaje claro."""
        self._cb_mlx_decoder = None
        self._cb_decoder_sin_pytorch = False
        try:
            import os
            if os.environ.get("CB_SIN_AHORRO") == "1" or device != "mps" or not getattr(self, "_cb_usar_mlx", False):
                return
            from acestep.models.mlx import mlx_available
            if not mlx_available():
                return
            from acestep.models.mlx.dit_model import MLXDiTDecoder
            from acestep.models.mlx.dit_convert import convert_and_load
            decoder = self.model.decoder
            mlx_decoder = MLXDiTDecoder.from_config(self.config)
            vacios0 = sum(1 for p in decoder.parameters() if p.numel() == 0)
            tam = sum(p.numel() * p.element_size() for p in decoder.parameters())
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[CB-AHORRO] No pude preparar la conversión anticipada del decoder (no es grave): {exc}")
            return
        decoder._cb_soltar = True
        try:
            convert_and_load(self.model, mlx_decoder)
        except BaseException as exc:  # noqa: BLE001
            if sum(1 for p in decoder.parameters() if p.numel() == 0) > vacios0:
                raise RuntimeError(f"El decoder quedó a medias al pasarlo a MLX ({exc}); hay que volver a encender el motor.") from exc
            logger.warning(f"[CB-AHORRO] La conversión anticipada del decoder falló (no es grave, se sigue como siempre): {exc}")
            return
        finally:
            decoder._cb_soltar = False
        self._cb_mlx_decoder = mlx_decoder
        logger.info(f"[CB-AHORRO] Decoder pasado a MLX antes de subir el modelo a la GPU; copia PyTorch liberada ({tam / 1e9:.1f} GB).")

'''

AYUDA_VAE = '''def _cb_ahorro_vae_ventana(chunk, overlap):  # CB-AHORRO v4
    """Ventana de decodificación del VAE más pequeña: el mismo audio con bastante menos memoria. El campo receptivo del decoder es de ±8,3 frames (medido), así que con 16
    de solape cada trozo sale igual que al decodificar entero salvo redondeos de ~3e-6 (−109 dBFS); 64/16 en vez de 512/64 baja el pico de ~5,3 a ~2 GB. Nunca agranda la ventana original."""
    import os
    if os.environ.get("CB_SIN_AHORRO") == "1":
        return chunk, overlap
    try:
        c = int(os.environ.get("CB_VAE_CHUNK", "64"))
        o = int(os.environ.get("CB_VAE_OVERLAP", "16"))
    except ValueError:
        return chunk, overlap
    if o < 16 or c < 64 or c <= 2 * o:   # con menos solape ya no se garantiza el audio; ventanas absurdas, tampoco
        return chunk, overlap
    c, o = min(c, chunk), min(o, overlap)
    if (c, o) != (chunk, overlap) and not getattr(_cb_ahorro_vae_ventana, "avisado", False):
        _cb_ahorro_vae_ventana.avisado = True
        logger.info(f"[CB-AHORRO] VAE: ventanas de {c}/{o} frames en vez de {chunk}/{overlap} (mismo audio salvo redondeos inaudibles, menos memoria).")
    return c, o


def _cb_ahorro_vae_limpiar(mx):  # CB-AHORRO v4
    """Antes de decodificar suelta la caché de MLX y la de la GPU de PyTorch (buffers de la difusión que ya no hacen falta): son GB que empujan al disco. Nunca rompe la decodificación."""
    import os
    if os.environ.get("CB_SIN_AHORRO") == "1":
        return
    try:
        antes = mx.get_cache_memory() / 1e9
        mx.clear_cache()
        logger.info(f"[CB-AHORRO] Caché de MLX soltada antes de decodificar el audio: {antes:.1f} GB.")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[CB-AHORRO] No pude soltar la caché de MLX antes del VAE (no es grave): {exc}")
    try:
        import gc
        import torch
        gc.collect()
        torch.mps.empty_cache()
    except Exception:  # noqa: BLE001
        pass


'''

AYUDA_ORQ = '''def _cb_ahorro_bf16(dispositivo, usar_mlx):  # CB-AHORRO v4
    """En el Mac (MPS) las piezas de PyTorch y el codificador de texto trabajan en bf16, la precisión nativa del modelo, en vez de fp32: la mitad de memoria (~2,8 GB menos)
    y el modelo se carga sin pasar por fp32. Solo si el decoder va a trabajar en MLX (si no, todo seguiría en PyTorch y se deja como estaba). CB_MPS_FP32=1 lo desactiva."""
    import os
    if dispositivo != "mps" or not usar_mlx or os.environ.get("CB_SIN_AHORRO") == "1" or os.environ.get("CB_MPS_FP32") == "1":
        return False
    try:
        from acestep.models.mlx import mlx_available
        if not mlx_available():
            return False
    except Exception:  # noqa: BLE001
        return False
    logger.info("[CB-AHORRO] MPS: piezas de PyTorch y codificador de texto en bf16 en vez de fp32 (la mitad de memoria; es la precisión nativa del modelo).")
    return True


'''

# (anclas que deben aparecer EXACTAMENTE una vez en el original, texto con el que se sustituyen)
CAMBIOS = {
    F_CONV: [
        ("def convert_decoder_weights(\n", AYUDA_CONV + "def convert_decoder_weights(\n"),
        ("    for key, value in state_dict.items():\n        np_val = value.detach().cpu().float().numpy()\n",
         "    for key in list(state_dict.keys()):  # CB-AHORRO v4: así la copia PyTorch se puede soltar tensor a tensor\n        value = state_dict.pop(key)\n        np_val = value.detach().cpu().float().numpy()\n"),
        ("        weights.append((new_key, mx.array(np_val)))\n",
         "        weights.append((new_key, _cb_ahorro_mx(mx, np_val)))  # CB-AHORRO v4\n        _cb_ahorro_soltar(decoder, key)  # CB-AHORRO v4\n        value = np_val = None  # CB-AHORRO v4\n"),
    ],
    F_INIT: [
        ("class MlxDitInitMixin:\n", AYUDA_INIT + "class MlxDitInitMixin:\n"),
        ("    def _init_mlx_dit(self, compile_model: bool = False) -> bool:\n", METODO_INIT + "    def _init_mlx_dit(self, compile_model: bool = False) -> bool:\n"),
        ("            mlx_decoder = MLXDiTDecoder.from_config(self.config)\n            convert_and_load(self.model, mlx_decoder)\n",
         "            mlx_decoder = getattr(self, \"_cb_mlx_decoder\", None)  # CB-AHORRO v4: ya convertido al cargar el modelo\n"
         "            self._cb_mlx_decoder = None  # CB-AHORRO v4\n"
         "            self._cb_decoder_sin_pytorch = mlx_decoder is not None  # CB-AHORRO v4\n"
         "            if mlx_decoder is None:  # CB-AHORRO v4\n"
         "                mlx_decoder = MLXDiTDecoder.from_config(self.config)\n"
         "                convert_and_load(self.model, mlx_decoder)\n"),
        ("            self.mlx_dit_compiled = compile_model\n", "            self.mlx_dit_compiled = compile_model\n            _cb_ahorro_liberar_decoder(self.model)  # CB-AHORRO v4\n"),
        ("            self.mlx_dit_compiled = False\n            return False\n",
         "            self.mlx_dit_compiled = False\n"
         "            if getattr(self, \"_cb_decoder_sin_pytorch\", False):  # CB-AHORRO v4: la copia PyTorch ya no existe, no se puede seguir sin MLX\n"
         "                raise RuntimeError(f\"El decoder MLX falló y la copia PyTorch ya estaba liberada ({exc}); hay que volver a encender el motor.\") from exc\n"
         "            return False\n"),
    ],
    F_LOAD: [
        ("        self._apply_cuda_bool_argsort_workaround()\n", "        self._apply_cuda_bool_argsort_workaround()\n        self._cb_precargar_mlx_dit(device)  # CB-AHORRO v4\n"),
    ],
    F_ORQ: [
        ("def _cuda_supports_bfloat16() -> bool:\n", AYUDA_ORQ + "def _cuda_supports_bfloat16() -> bool:\n"),
        ("            self.offload_dit_to_cpu = offload_dit_to_cpu\n", "            self.offload_dit_to_cpu = offload_dit_to_cpu\n            self._cb_usar_mlx = bool(use_mlx_dit)  # CB-AHORRO v4\n"),
        ("                self.dtype = torch.bfloat16 if resolved_device == \"xpu\" else torch.float32\n",
         "                self.dtype = torch.bfloat16 if (resolved_device == \"xpu\" or _cb_ahorro_bf16(resolved_device, use_mlx_dit)) else torch.float32  # CB-AHORRO v4\n"),
    ],
    F_VAE: [
        ("class MlxVaeDecodeNativeMixin:\n", AYUDA_VAE + "class MlxVaeDecodeNativeMixin:\n"),
        ("        t_start = _time.time()\n        latents_np = latents_torch.detach().cpu().float().numpy()\n",
         "        t_start = _time.time()\n        _cb_ahorro_vae_limpiar(mx)  # CB-AHORRO v4\n        latents_np = latents_torch.detach().cpu().float().numpy()\n"),
        ("        mlx_overlap = 64\n", "        mlx_overlap = 64\n        mlx_chunk, mlx_overlap = _cb_ahorro_vae_ventana(mlx_chunk, mlx_overlap)  # CB-AHORRO v4\n"),
    ],
}


def _leer(p):
    with open(p, "r", encoding="utf-8") as f: return f.read()


def _escribir(p, txt):
    """Escritura atómica (fichero temporal en la misma carpeta + renombrar) conservando los permisos."""
    modo = os.stat(p).st_mode & 0o777; fd, tmp = tempfile.mkstemp(prefix=".cb-ahorro-", dir=os.path.dirname(p))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f: f.write(txt)
        os.chmod(tmp, modo); os.replace(tmp, p)
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise


def _escribir_nuevo(p, txt):
    with open(p, "w", encoding="utf-8") as f: f.write(txt)


def _parchear(txt, cambios):
    """(texto nuevo, '') o (None, motivo). Cada ancla debe aparecer exactamente una vez."""
    for ancla, nuevo in cambios:
        if txt.count(ancla) != 1: return None, f"no encuentro la línea {ancla.strip()[:60]!r} (el motor cambió)"
        txt = txt.replace(ancla, nuevo)
    return txt, ""


def _deshacer(txt, cambios):
    for ancla, nuevo in reversed(cambios):
        if txt.count(nuevo) != 1: return None
        txt = txt.replace(nuevo, ancla)
    return txt


def _compila(txt, ruta):
    try: compile(txt, ruta, "exec"); return True
    except (SyntaxError, ValueError): return False


def _marcado(txt):
    """True si el fichero ya lleva ESTE parche; «otra» si lleva uno de otra versión (no se mezcla)."""
    if MARCA in txt: return True
    return "CB-AHORRO v" in txt and "otra"


def _original_guardado(ruta):
    """El fichero tal como estaba antes de cualquier versión del parche (la copia *.cb-orig); None si no hay copia o ella misma lleva alguna marca."""
    try: orig = _leer(ruta + ".cb-orig")
    except OSError: return None
    return None if "CB-AHORRO v" in orig else orig


def estado(ace_dir=None):
    """Qué hay ahora en el clon del motor. aplicado = todas las piezas puestas; parcheable = se puede aplicar ahora."""
    base = ace_dir or ACE_DIR; r = {"existe": os.path.isdir(os.path.join(base, "acestep")), "aplicado": False, "parcial": False, "parcheable": False, "desactivado": os.environ.get("CB_SIN_AHORRO") == "1", "archivos": {}}
    if not r["existe"]: return r
    for rel, cambios in CAMBIOS.items():
        ruta = os.path.join(base, rel)
        try: txt = _leer(ruta)
        except OSError: r["archivos"][rel] = "falta"; continue
        m = _marcado(txt)
        if m is True: r["archivos"][rel] = "aplicado"
        elif m:   # lleva una versión anterior del parche: se puede poner la nueva si la copia del original sigue encajando
            orig = _original_guardado(ruta); r["archivos"][rel] = "actualizable" if orig is not None and _parchear(orig, cambios)[0] is not None else "otra-version"
        else: r["archivos"][rel] = "original" if _parchear(txt, cambios)[0] is not None else "distinto"
    est = list(r["archivos"].values()); r["aplicado"] = all(e == "aplicado" for e in est) and len(est) == len(CAMBIOS)
    r["parcial"] = "aplicado" in est and not r["aplicado"]; r["parcheable"] = all(e in ("original", "aplicado", "actualizable") for e in est) and any(e in ("original", "actualizable") for e in est)
    return r


def aplicar(ace_dir=None):
    """Pone el ahorro de memoria en el clon del motor. Devuelve {ok, estado, msg, cambiados}. Estados: aplicado, ya-estaba, desactivado, no-hay-motor, no-encaja, error."""
    base = ace_dir or ACE_DIR
    if os.environ.get("CB_SIN_AHORRO") == "1": return {"ok": False, "estado": "desactivado", "msg": "Ahorro de memoria del motor desactivado (CB_SIN_AHORRO=1).", "cambiados": []}
    if not os.path.isdir(os.path.join(base, "acestep")): return {"ok": False, "estado": "no-hay-motor", "msg": "No encuentro el motor de música en " + base + ".", "cambiados": []}
    nuevos = {}
    try:
        for rel, cambios in CAMBIOS.items():
            ruta = os.path.join(base, rel); txt = _leer(ruta); m = _marcado(txt)
            if m is True: continue
            if m:   # versión anterior del parche: se parte de la copia del original (si no hay copia limpia, no se toca nada)
                limpio = _original_guardado(ruta)
                if limpio is None: return {"ok": False, "estado": "no-encaja", "msg": f"No toco el motor: {rel} lleva un parche de otra versión (hay que deshacerlo antes).", "cambiados": []}
                txt = limpio
            nuevo, motivo = _parchear(txt, cambios)
            if nuevo is None: return {"ok": False, "estado": "no-encaja", "msg": f"No toco el motor: {rel}: {motivo}.", "cambiados": []}
            if not _compila(nuevo, ruta): return {"ok": False, "estado": "no-encaja", "msg": f"No toco el motor: el resultado en {rel} no compila.", "cambiados": []}
            nuevos[rel] = (ruta, txt, nuevo)
        if not nuevos: return {"ok": True, "estado": "ya-estaba", "msg": "El ahorro de memoria del motor ya estaba aplicado.", "cambiados": []}
        for rel, (ruta, orig, nuevo) in nuevos.items():   # primero las copias de seguridad de TODO, luego las escrituras
            if not os.path.exists(ruta + ".cb-orig"): _escribir_nuevo(ruta + ".cb-orig", orig)
        for rel, (ruta, orig, nuevo) in nuevos.items(): _escribir(ruta, nuevo)
        return {"ok": True, "estado": "aplicado", "msg": "Ahorro de memoria del motor aplicado (el decoder pasa a MLX en bf16 antes de subir el modelo a la GPU, no se guarda la copia repetida, las piezas de PyTorch trabajan en bf16 y el audio se decodifica en ventanas pequeñas). Se nota al encender el motor la próxima vez.", "cambiados": sorted(nuevos)}
    except Exception as e:
        return {"ok": False, "estado": "error", "msg": "No pude aplicar el ahorro de memoria del motor: " + str(e)[:200], "cambiados": []}


def revertir(ace_dir=None):
    """Deja el motor como estaba. Primero deshace los cambios uno a uno; si el motor cambió, restaura la copia *.cb-orig."""
    base = ace_dir or ACE_DIR; hechos = []; fallos = []
    for rel, cambios in CAMBIOS.items():
        ruta = os.path.join(base, rel)
        try: txt = _leer(ruta)
        except OSError: continue
        m = _marcado(txt)
        if not m: continue
        orig = _deshacer(txt, cambios) if m is True else None   # de otra versión no hay deshacer exacto: va directo a la copia
        if orig is None or not _compila(orig, ruta): orig = _original_guardado(ruta)
        if orig is None: fallos.append(rel); continue
        _escribir(ruta, orig); hechos.append(rel)
    return {"ok": not fallos, "revertidos": hechos, "fallos": fallos}


if __name__ == "__main__":
    orden = sys.argv[1] if len(sys.argv) > 1 else "estado"
    res = {"estado": estado, "aplicar": aplicar, "revertir": revertir}.get(orden)
    if not res: sys.exit("Uso: motor-ahorro.py [estado|aplicar|revertir]")
    print(json.dumps(res(), ensure_ascii=False, indent=1))

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas del ahorro de memoria del motor de música (scripts/motor-ahorro.py, versión 4).
Lo que se vigila: el parche se pone una sola vez, deja copia del original, no toca NADA si el motor no encaja, se actualiza solo desde una versión anterior,
se deshace entero y el código que inserta hace lo que debe: el decoder se pasa a MLX ANTES de subir el modelo a la GPU, va soltando la copia PyTorch tensor
a tensor, queda en bf16 solo cuando es exacto, si algo falla a medias la carga FALLA (nunca se genera con un decoder a medias), las piezas de PyTorch
trabajan en bf16 en el Mac solo si el decoder va en MLX (y nunca en otros dispositivos), y el VAE decodifica en ventanas pequeñas (64/16, nunca más grandes
que las del motor) soltando antes la caché de MLX y la de la GPU.
Se ejecutan con:   python3 tests/test_motor_ahorro.py        (desde la carpeta del proyecto)
No tocan el motor real: trabajan sobre copias mínimas en una carpeta temporal. Una sola prueba LEE (sin escribir) el motor real, si existe, para avisar si cambió."""
import os
import sys
import json
import shutil
import tempfile
import unittest
import importlib.util
import subprocess
import types
from unittest import mock

sys.dont_write_bytecode = True
RAIZ = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
RUTA = os.path.join(RAIZ, "scripts", "motor-ahorro.py")
os.environ.pop("CB_SIN_AHORRO", None)
os.environ.pop("CB_ACE_DIR", None)


def cargar(ruta, nombre):
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    m = importlib.util.module_from_spec(spec)
    sys.modules[nombre] = m
    spec.loader.exec_module(m)
    return m


MA = cargar(RUTA, "motor_ahorro_test")

# Copias MÍNIMAS con las mismas líneas ancla que el motor (no son el código del motor): lo justo para probar el parche
CONV = '''# Weight conversion (fixture)
import logging
import numpy as np

logger = logging.getLogger(__name__)


def convert_decoder_weights(
    pytorch_model,
):
    """Convert."""
    import mlx.core as mx

    decoder = pytorch_model.decoder
    state_dict = decoder.state_dict()

    weights = []

    for key, value in state_dict.items():
        np_val = value.detach().cpu().float().numpy()
        new_key = key
        if "rotary_emb" in key:
            continue

        weights.append((new_key, mx.array(np_val)))

    return weights
'''
INIT = '''"""fixture"""

from loguru import logger


class MlxDitInitMixin:
    """Fixture."""

    def _init_mlx_dit(self, compile_model: bool = False) -> bool:
        try:
            from acestep.models.mlx import mlx_available

            if not mlx_available():
                return False

            from acestep.models.mlx.dit_model import MLXDiTDecoder
            from acestep.models.mlx.dit_convert import convert_and_load

            mlx_decoder = MLXDiTDecoder.from_config(self.config)
            convert_and_load(self.model, mlx_decoder)
            mlx_decoder.materialize_static_buffers()
            self.mlx_decoder = mlx_decoder
            self.use_mlx_dit = True
            self.mlx_dit_compiled = compile_model
            logger.info("ok")
            return True
        except Exception as exc:  # noqa: BLE001
            logger.warning(f"[MLX-DiT] Failed to initialize MLX decoder (non-fatal): {exc}")
            self.mlx_decoder = None
            self.use_mlx_dit = False
            self.mlx_dit_compiled = False
            return False
'''
LOAD = '''# loader (fixture)
class Loader:
    def _load_main_model_from_checkpoint(self, *, model_checkpoint_path, device):
        self.model = self.cargar_modelo()
        self.config = self.model.config
        self._sync_alignment_config()
        self._apply_cuda_bool_argsort_workaround()

        if not self.offload_to_cpu:
            self.model = self.model.to(device).to(self.dtype)
        self.model.eval()
'''
ORQ = '''# orchestrator (fixture)
import torch
from loguru import logger


def _cuda_supports_bfloat16() -> bool:
    return True


class Orq:
    dispositivo = "mps"

    def initialize_service(self, use_mlx_dit=True, offload_dit_to_cpu=False):
        try:
            self.offload_to_cpu = False
            self.offload_dit_to_cpu = offload_dit_to_cpu
            resolved_device = self.dispositivo
            if resolved_device == "cuda":
                self.dtype = torch.float16
            else:
                self.dtype = torch.bfloat16 if resolved_device == "xpu" else torch.float32
            self.listo = True
            return "ok"
        except Exception:
            return None
'''
VAE = '''"""Native MLX VAE decode helpers (fixture)."""

import math
import time as _time

from loguru import logger
from tqdm import tqdm


class MlxVaeDecodeNativeMixin:
    """Decode MLX latents with optional overlap-discard tiling."""

    def _mlx_vae_decode(self, latents_torch):
        """Decode."""
        import mlx.core as mx

        t_start = _time.time()
        latents_np = latents_torch.detach().cpu().float().numpy()
        return latents_np

    def _mlx_decode_single(self, z_nlc, decode_fn=None):
        """Decode one sample."""
        import mlx.core as mx

        latent_frames = z_nlc.shape[1]
        mlx_chunk = max(192, getattr(self, "mlx_vae_chunk_size", 512))
        mlx_overlap = 64

        if latent_frames <= mlx_chunk:
            return decode_fn(z_nlc)

        stride = mlx_chunk - 2 * mlx_overlap
        num_steps = math.ceil(latent_frames / stride)
        partes = []
        for idx in tqdm(range(num_steps), desc="Decoding audio chunks"):
            core_start = idx * stride
            core_end = min(core_start + stride, latent_frames)
            win_start = max(0, core_start - mlx_overlap)
            win_end = min(latent_frames, core_end + mlx_overlap)
            partes.append(decode_fn(z_nlc[:, win_start:win_end, :]))
        return partes
'''


def escribir(ruta, txt, modo=None):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w", encoding="utf-8") as f:
        f.write(txt)
    if modo is not None:
        os.chmod(ruta, modo)


def leer(ruta):
    with open(ruta, "r", encoding="utf-8") as f:
        return f.read()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ahorrotest.")
        self.ace = os.path.join(self.tmp, "ACE-Step-1.5")
        self.f_conv = os.path.join(self.ace, MA.F_CONV)
        self.f_init = os.path.join(self.ace, MA.F_INIT)
        self.f_load = os.path.join(self.ace, MA.F_LOAD)
        self.f_orq = os.path.join(self.ace, MA.F_ORQ)
        self.f_vae = os.path.join(self.ace, MA.F_VAE)
        self.todos = (self.f_conv, self.f_init, self.f_load, self.f_orq, self.f_vae)
        self.originales = (CONV, INIT, LOAD, ORQ, VAE)
        self.rels = [MA.F_CONV, MA.F_INIT, MA.F_LOAD, MA.F_ORQ, MA.F_VAE]
        escribir(self.f_conv, CONV)
        escribir(self.f_init, INIT)
        escribir(self.f_load, LOAD)
        escribir(self.f_orq, ORQ)
        escribir(self.f_vae, VAE)
        os.environ.pop("CB_SIN_AHORRO", None)

    def tearDown(self):
        os.environ.pop("CB_SIN_AHORRO", None)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Parche(Base):
    def test_estado_original(self):
        e = MA.estado(self.ace)
        self.assertTrue(e["existe"])
        self.assertFalse(e["aplicado"])
        self.assertFalse(e["parcial"])
        self.assertTrue(e["parcheable"])
        self.assertEqual(set(e["archivos"].values()), {"original"})
        self.assertEqual(len(e["archivos"]), 5)

    def test_aplicar_pone_las_cinco_piezas_y_compila(self):
        r = MA.aplicar(self.ace)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["estado"], "aplicado")
        self.assertEqual(sorted(r["cambiados"]), sorted(self.rels))
        for f in self.todos:
            txt = leer(f)
            self.assertIn(MA.MARCA, txt)
            compile(txt, f, "exec")
        conv = leer(self.f_conv)
        self.assertIn("_cb_ahorro_mx(mx, np_val)", conv)
        self.assertIn("_cb_ahorro_soltar(decoder, key)", conv)
        self.assertIn("value = state_dict.pop(key)", conv)
        self.assertNotIn("mx.array(np_val)))", conv.split("def convert_decoder_weights")[1])
        ini = leer(self.f_init)
        self.assertIn("def _cb_precargar_mlx_dit(self, device)", ini)
        self.assertIn("_cb_ahorro_liberar_decoder(self.model)", ini)
        # la copia PyTorch de reserva se suelta DESPUÉS de dejar el decoder MLX como activo (si algo fallara antes, no se libera nada)
        self.assertLess(ini.index("self.use_mlx_dit = True"), ini.index("_cb_ahorro_liberar_decoder(self.model)  # " + MA.MARCA))
        # si falla con la copia PyTorch ya soltada, no se devuelve False en silencio: se lanza el error
        cola = ini.split("Failed to initialize MLX decoder")[1]
        self.assertLess(cola.index("raise RuntimeError"), cola.index("return False"))
        carga = leer(self.f_load)
        self.assertLess(carga.index("_apply_cuda_bool_argsort_workaround()"), carga.index("self._cb_precargar_mlx_dit(device)"))
        self.assertLess(carga.index("self._cb_precargar_mlx_dit(device)"), carga.index("self.model.to(device)"))   # ANTES de subir el modelo a la GPU
        orq = leer(self.f_orq)
        self.assertIn("self._cb_usar_mlx = bool(use_mlx_dit)", orq)
        # el tipo de las piezas de PyTorch en el Mac sale del ayudante (que solo dice sí en mps con MLX); el ayudante está definido ANTES de usarse
        self.assertIn("else torch.float32  # " + MA.MARCA, orq)
        self.assertIn("_cb_ahorro_bf16(resolved_device, use_mlx_dit)", orq)
        self.assertLess(orq.index("def _cb_ahorro_bf16(dispositivo, usar_mlx)"), orq.index("def _cuda_supports_bfloat16() -> bool:"))
        self.assertLess(orq.index("def _cuda_supports_bfloat16() -> bool:"), orq.index("class Orq:"))
        vae = leer(self.f_vae)
        self.assertIn("def _cb_ahorro_vae_ventana(chunk, overlap)", vae)
        self.assertIn("def _cb_ahorro_vae_limpiar(mx)", vae)
        # la ventana se ajusta justo después de fijar los valores del motor y ANTES de decidir si hace falta trocear
        corto = vae.split("def _mlx_decode_single")[1]
        self.assertLess(corto.index("mlx_overlap = 64"), corto.index("_cb_ahorro_vae_ventana(mlx_chunk, mlx_overlap)"))
        self.assertLess(corto.index("_cb_ahorro_vae_ventana(mlx_chunk, mlx_overlap)"), corto.index("if latent_frames <= mlx_chunk"))
        # y la caché de MLX se suelta antes de pasar los latentes a numpy
        entero = vae.split("def _mlx_vae_decode")[1].split("def _mlx_decode_single")[0]
        self.assertLess(entero.index("_cb_ahorro_vae_limpiar(mx)"), entero.index("latents_np = "))
        e = MA.estado(self.ace)
        self.assertTrue(e["aplicado"])
        self.assertFalse(e["parcheable"])

    def test_es_idempotente(self):
        MA.aplicar(self.ace)
        antes = tuple(leer(f) for f in self.todos)
        marcas = leer(self.f_conv).count(MA.MARCA)
        r = MA.aplicar(self.ace)
        self.assertTrue(r["ok"])
        self.assertEqual(r["estado"], "ya-estaba")
        self.assertEqual(r["cambiados"], [])
        self.assertEqual(tuple(leer(f) for f in self.todos), antes)
        self.assertEqual(leer(self.f_conv).count(MA.MARCA), marcas)   # nada se duplica
        self.assertEqual(leer(self.f_conv).count("def _cb_ahorro_mx"), 1)
        self.assertEqual(leer(self.f_conv).count("def _cb_ahorro_soltar"), 1)
        self.assertEqual(leer(self.f_init).count("def _cb_ahorro_liberar_decoder"), 1)
        self.assertEqual(leer(self.f_init).count("def _cb_precargar_mlx_dit"), 1)
        self.assertEqual(leer(self.f_vae).count("def _cb_ahorro_vae_ventana"), 1)
        self.assertEqual(leer(self.f_vae).count("def _cb_ahorro_vae_limpiar"), 1)
        self.assertEqual(leer(self.f_orq).count("def _cb_ahorro_bf16"), 1)
        self.assertEqual(leer(self.f_orq).count("_cb_usar_mlx = bool(use_mlx_dit)"), 1)

    def test_deja_copia_del_original(self):
        MA.aplicar(self.ace)
        for f, orig in zip(self.todos, self.originales):
            self.assertEqual(leer(f + ".cb-orig"), orig)
        MA.aplicar(self.ace)   # una segunda vez no pisa la copia con el parcheado
        self.assertEqual(leer(self.f_conv + ".cb-orig"), CONV)

    def test_conserva_los_permisos(self):
        os.chmod(self.f_conv, 0o755)
        MA.aplicar(self.ace)
        self.assertEqual(os.stat(self.f_conv).st_mode & 0o777, 0o755)

    def test_revertir_deja_el_original_exacto(self):
        MA.aplicar(self.ace)
        r = MA.revertir(self.ace)
        self.assertTrue(r["ok"], r)
        self.assertEqual(sorted(r["revertidos"]), sorted(self.rels))
        for f, orig in zip(self.todos, self.originales):
            self.assertEqual(leer(f), orig)
        r2 = MA.revertir(self.ace)   # ya no hay nada que deshacer
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["revertidos"], [])
        self.assertTrue(MA.aplicar(self.ace)["ok"])   # y se puede volver a poner

    def test_revertir_si_el_motor_cambio_restaura_la_copia(self):
        MA.aplicar(self.ace)
        # alguien retocó la línea parcheada (un espacio menos antes del comentario): el deshacer exacto ya no puede, así que se usa la copia *.cb-orig
        retocado = leer(self.f_conv).replace("_cb_ahorro_mx(mx, np_val)))  # " + MA.MARCA, "_cb_ahorro_mx(mx, np_val))) # " + MA.MARCA)
        self.assertNotEqual(retocado, leer(self.f_conv))
        escribir(self.f_conv, retocado)
        r = MA.revertir(self.ace)
        self.assertTrue(r["ok"], r)
        self.assertEqual(leer(self.f_conv), CONV)

    def test_no_encaja_no_toca_nada(self):
        escribir(self.f_init, INIT.replace("self.mlx_dit_compiled = compile_model\n", "self.mlx_dit_compiled = bool(compile_model)\n"))   # el motor cambió esa línea
        cambiado = leer(self.f_init)
        r = MA.aplicar(self.ace)
        self.assertFalse(r["ok"])
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("mlx_dit_init.py", r["msg"])
        for f, orig in ((self.f_conv, CONV), (self.f_load, LOAD), (self.f_orq, ORQ), (self.f_vae, VAE)):   # TODO o NADA: tampoco los otros ficheros
            self.assertEqual(leer(f), orig)
            self.assertFalse(os.path.exists(f + ".cb-orig"))
        self.assertEqual(leer(self.f_init), cambiado)
        e = MA.estado(self.ace)
        self.assertFalse(e["parcheable"])
        self.assertEqual(e["archivos"][MA.F_INIT], "distinto")

    def test_no_encaja_si_cambia_el_cargador(self):
        escribir(self.f_load, LOAD.replace("self._apply_cuda_bool_argsort_workaround()\n", "self._apply_cuda_bool_argsort_workaround(True)\n"))
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("init_service_loader.py", r["msg"])
        self.assertEqual(leer(self.f_conv), CONV)

    def test_no_encaja_si_cambia_como_el_motor_elige_el_tipo(self):
        escribir(self.f_orq, ORQ.replace('self.dtype = torch.bfloat16 if resolved_device == "xpu" else torch.float32', 'self.dtype = torch.float32'))   # el motor ya no decide así
        cambiado = leer(self.f_orq)
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("init_service_orchestrator.py", r["msg"])
        for f, orig in ((self.f_conv, CONV), (self.f_init, INIT), (self.f_load, LOAD), (self.f_vae, VAE)):   # TODO o NADA
            self.assertEqual(leer(f), orig)
        self.assertEqual(leer(self.f_orq), cambiado)

    def test_ancla_repetida_tampoco_se_toca(self):
        escribir(self.f_conv, CONV + "\n\ndef otra():\n    if True:\n        weights.append((new_key, mx.array(np_val)))\n")   # la misma línea ancla, dos veces
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertEqual(leer(self.f_init), INIT)

    def test_un_parche_de_otra_version_no_se_mezcla(self):
        escribir(self.f_orq, ORQ + "# CB-AHORRO v1\n")
        e = MA.estado(self.ace)
        self.assertEqual(e["archivos"][MA.F_ORQ], "otra-version")
        self.assertFalse(e["parcheable"])
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("otra versión", r["msg"])
        self.assertEqual(leer(self.f_conv), CONV)

    def _version_anterior(self):
        """Deja el clon como si lo hubiera parcheado una versión anterior: mismo código, marca distinta y la copia del original intacta."""
        MA.aplicar(self.ace)
        for f in self.todos:
            escribir(f, leer(f).replace(MA.MARCA, "CB-AHORRO v2"))

    def test_se_actualiza_solo_desde_una_version_anterior(self):
        MA.aplicar(self.ace)
        esperado = tuple(leer(f) for f in self.todos)
        self._version_anterior()
        e = MA.estado(self.ace)
        self.assertEqual(set(e["archivos"].values()), {"actualizable"})
        self.assertTrue(e["parcheable"])
        self.assertFalse(e["aplicado"])
        r = MA.aplicar(self.ace)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["estado"], "aplicado")
        self.assertEqual(sorted(r["cambiados"]), sorted(self.rels))
        self.assertEqual(tuple(leer(f) for f in self.todos), esperado)   # queda exactamente igual que una instalación limpia
        for f, orig in zip(self.todos, self.originales):
            self.assertEqual(leer(f + ".cb-orig"), orig)   # y la copia del original sigue siendo la original
            self.assertNotIn("CB-AHORRO v2", leer(f))
        self.assertTrue(MA.estado(self.ace)["aplicado"])

    def test_si_solo_una_pieza_era_antigua_solo_se_cambia_esa(self):
        MA.aplicar(self.ace)
        escribir(self.f_vae, leer(self.f_vae).replace(MA.MARCA, "CB-AHORRO v2"))
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "aplicado")
        self.assertEqual(r["cambiados"], [MA.F_VAE])
        self.assertTrue(MA.estado(self.ace)["aplicado"])

    def test_version_anterior_sin_copia_limpia_no_se_toca_nada(self):
        self._version_anterior()
        os.unlink(self.f_vae + ".cb-orig")
        antes = tuple(leer(f) for f in self.todos)
        e = MA.estado(self.ace)
        self.assertEqual(e["archivos"][MA.F_VAE], "otra-version")
        self.assertFalse(e["parcheable"])
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("otra versión", r["msg"])
        self.assertEqual(tuple(leer(f) for f in self.todos), antes)   # ni siquiera las demás piezas

    def test_version_anterior_con_copia_que_ya_no_encaja_no_se_toca(self):
        self._version_anterior()
        escribir(self.f_conv + ".cb-orig", CONV.replace("def convert_decoder_weights(\n", "def convert_decoder_weights_nueva(\n"))   # el motor se actualizó: la copia es de antes
        antes = tuple(leer(f) for f in self.todos)
        self.assertEqual(MA.estado(self.ace)["archivos"][MA.F_CONV], "otra-version")
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertEqual(tuple(leer(f) for f in self.todos), antes)

    def test_revertir_tambien_deshace_una_version_anterior(self):
        self._version_anterior()
        r = MA.revertir(self.ace)
        self.assertTrue(r["ok"], r)
        self.assertEqual(sorted(r["revertidos"]), sorted(self.rels))
        for f, orig in zip(self.todos, self.originales):
            self.assertEqual(leer(f), orig)

    def test_si_lo_que_sale_no_compila_no_se_escribe(self):
        cambios = dict(MA.CAMBIOS)
        cambios[MA.F_CONV] = [("def convert_decoder_weights(\n", "def (((roto(\n")]
        with mock.patch.object(MA, "CAMBIOS", cambios):
            r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("no compila", r["msg"])
        for f, orig in zip(self.todos, self.originales):
            self.assertEqual(leer(f), orig)

    def test_no_encaja_si_cambia_el_decodificador_de_audio(self):
        escribir(self.f_vae, VAE.replace("        mlx_overlap = 64\n", "        mlx_overlap = 48\n"))   # el motor retocó el solape
        cambiado = leer(self.f_vae)
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "no-encaja")
        self.assertIn("mlx_vae_decode_native.py", r["msg"])
        for f, orig in ((self.f_conv, CONV), (self.f_init, INIT), (self.f_load, LOAD), (self.f_orq, ORQ)):
            self.assertEqual(leer(f), orig)   # TODO o NADA
        self.assertEqual(leer(self.f_vae), cambiado)

    def test_parcial_se_completa(self):
        MA.aplicar(self.ace)
        escribir(self.f_load, LOAD)   # uno de los cinco vuelve a su estado original
        e = MA.estado(self.ace)
        self.assertTrue(e["parcial"])
        self.assertFalse(e["aplicado"])
        r = MA.aplicar(self.ace)
        self.assertEqual(r["estado"], "aplicado")
        self.assertEqual(r["cambiados"], [MA.F_LOAD])
        self.assertTrue(MA.estado(self.ace)["aplicado"])

    def test_sin_motor(self):
        r = MA.aplicar(os.path.join(self.tmp, "no-existe"))
        self.assertFalse(r["ok"])
        self.assertEqual(r["estado"], "no-hay-motor")
        self.assertFalse(MA.estado(os.path.join(self.tmp, "no-existe"))["existe"])

    def test_desactivado_con_la_variable(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        r = MA.aplicar(self.ace)
        self.assertFalse(r["ok"])
        self.assertEqual(r["estado"], "desactivado")
        self.assertEqual(leer(self.f_conv), CONV)
        self.assertTrue(MA.estado(self.ace)["desactivado"])

    def test_la_linea_de_ordenes(self):
        env = dict(os.environ, CB_ACE_DIR=self.ace)
        def orden(*a):
            p = subprocess.run([sys.executable, "-I", RUTA] + list(a), env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            return json.loads(p.stdout)
        self.assertTrue(orden("estado")["parcheable"])
        self.assertEqual(orden("aplicar")["estado"], "aplicado")
        self.assertTrue(orden("estado")["aplicado"])
        self.assertTrue(orden("revertir")["ok"])
        self.assertEqual(leer(self.f_conv), CONV)
        p = subprocess.run([sys.executable, "-I", RUTA, "loquesea"], env=env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(p.returncode, 0)


class FalsoArray:
    """Un «mx.array» de mentira que apunta lo que le hacen."""
    def __init__(self, dtype, valor=None, reg=None):
        self.dtype, self.valor, self.reg = dtype, valor, reg if reg is not None else []

    def astype(self, dt):
        self.reg.append(("astype", dt))
        return FalsoArray(dt, self.valor, self.reg)

    def item(self):
        return self.valor


class FalsoMX:
    float32, bfloat16 = "f32", "bf16"

    def __init__(self, exacto=True):
        self.exacto, self.reg = exacto, []

    def array(self, x):
        self.reg.append(("array", x.dtype))
        return FalsoArray("f32", None, self.reg)

    def array_equal(self, a, b):
        self.reg.append(("array_equal", a.dtype, b.dtype))
        return FalsoArray("bool", self.exacto, self.reg)

    def eval(self, *a):
        self.reg.append(("eval", len(a)))


class AyudaMX(unittest.TestCase):
    def setUp(self):
        os.environ.pop("CB_SIN_AHORRO", None)
        self.ns = {"np": types.SimpleNamespace(float32="f32")}
        exec(compile(MA.AYUDA_CONV, "ayuda_conv", "exec"), self.ns)
        self.f = self.ns["_cb_ahorro_mx"]

    def tearDown(self):
        os.environ.pop("CB_SIN_AHORRO", None)

    def test_si_es_exacto_devuelve_bf16(self):
        mx = FalsoMX(exacto=True)
        r = self.f(mx, types.SimpleNamespace(dtype="f32"))
        self.assertEqual(r.dtype, "bf16")
        self.assertIn(("array_equal", "f32", "f32"), mx.reg)   # compara la vuelta a fp32 con el original
        self.assertIn(("eval", 2), mx.reg)                      # evalúa tensor a tensor (no acumula copias)

    def test_si_no_es_exacto_se_queda_en_fp32(self):
        mx = FalsoMX(exacto=False)
        r = self.f(mx, types.SimpleNamespace(dtype="f32"))
        self.assertEqual(r.dtype, "f32")

    def test_otro_tipo_no_se_toca(self):
        mx = FalsoMX()
        r = self.f(mx, types.SimpleNamespace(dtype="i64"))
        self.assertEqual(r.dtype, "f32")
        self.assertNotIn("astype", [x[0] for x in mx.reg])
        self.assertIn(("eval", 1), mx.reg)   # igualmente queda evaluado antes de soltar la copia PyTorch

    def test_desactivado_no_convierte(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        mx = FalsoMX()
        r = self.f(mx, types.SimpleNamespace(dtype="f32"))
        self.assertEqual(r.dtype, "f32")
        self.assertNotIn("astype", [x[0] for x in mx.reg])

    @unittest.skipUnless(importlib.util.find_spec("mlx") and importlib.util.find_spec("numpy"), "hace falta MLX y numpy (el Python del motor)")
    def test_con_mlx_de_verdad(self):
        import numpy as np
        import mlx.core as mx
        ns = {"np": np}
        exec(compile(MA.AYUDA_CONV, "ayuda_conv", "exec"), ns)
        f = ns["_cb_ahorro_mx"]
        mx.random.seed(3)
        exacto = mx.random.normal((64, 96)).astype(mx.bfloat16).astype(mx.float32)   # valores que SÍ caben en bf16
        r = f(mx, np.array(exacto))
        self.assertEqual(r.dtype, mx.bfloat16)
        self.assertTrue(bool(mx.array_equal(r.astype(mx.float32), exacto).item()))   # sin perder ni un bit
        libre = np.random.RandomState(1).randn(64, 96).astype(np.float32)             # fp32 normal: NO cabe exacto en bf16
        r2 = f(mx, libre)
        self.assertEqual(r2.dtype, mx.float32)
        self.assertTrue(np.array_equal(np.array(r2), libre))
        r3 = f(mx, np.arange(5, dtype=np.int64))
        self.assertNotEqual(r3.dtype, mx.bfloat16)

    @unittest.skipUnless(importlib.util.find_spec("mlx") and importlib.util.find_spec("numpy"), "hace falta MLX y numpy (el Python del motor)")
    def test_mlx_copia_los_datos_asi_que_soltar_la_copia_de_torch_es_seguro(self):
        import numpy as np
        import mlx.core as mx
        ns = {"np": np}
        exec(compile(MA.AYUDA_CONV, "ayuda_conv", "exec"), ns)
        f = ns["_cb_ahorro_mx"]
        origen = np.arange(12, dtype=np.float32).reshape(3, 4)
        r = f(mx, origen)
        origen[:] = -1.0   # lo que pase con la copia de PyTorch después no puede cambiar el decoder MLX
        self.assertTrue(np.array_equal(np.array(r.astype(mx.float32)), np.arange(12, dtype=np.float32).reshape(3, 4)))


class Param:
    def __init__(self, n, tam=4):
        self.n, self.tam, self.dtype, self.device, self.data = n, tam, "f32", "mps", "grande"

    def numel(self):
        return self.n if self.data == "grande" else 0

    def element_size(self):
        return self.tam


class FalsoLogger:
    def __init__(self):
        self.info_, self.warn_ = [], []

    def info(self, m, *a):
        self.info_.append(m)

    def warning(self, m, *a):
        self.warn_.append(m)


def torch_falso(vacios, vaciada=None, empty_cache=None):
    def empty(n, dtype=None, device=None):
        vacios.append((n, dtype, device))
        return "vacio"
    mps = types.SimpleNamespace(empty_cache=empty_cache or (lambda: (vaciada if vaciada is not None else []).append(1)))
    return types.SimpleNamespace(empty=empty, mps=mps, float32="f32", bfloat16="bf16", float16="f16")


class AyudaSoltar(unittest.TestCase):
    """_cb_ahorro_soltar: suelta el tensor PyTorch ya convertido, solo si el decoder está marcado para ello."""
    class Dec:
        def __init__(self, params, soltar):
            self._cb_soltar, self.params, self.pedidos = soltar, params, []

        def get_parameter(self, k):
            self.pedidos.append(k)
            if k not in self.params:
                raise AttributeError("`%s` is not an nn.Parameter" % k)
            return self.params[k]

    def setUp(self):
        self.ns = {}
        exec(compile(MA.AYUDA_CONV, "ayuda_conv", "exec"), self.ns)
        self.f = self.ns["_cb_ahorro_soltar"]
        self.vacios = []

    def test_suelta_el_parametro_si_esta_marcado(self):
        p = Param(10)
        dec = self.Dec({"a.weight": p}, True)
        with mock.patch.dict(sys.modules, {"torch": torch_falso(self.vacios)}):
            self.f(dec, "a.weight")
        self.assertEqual(p.data, "vacio")
        self.assertEqual(self.vacios, [(0, "f32", "mps")])   # vacío, mismo tipo y mismo dispositivo

    def test_no_hace_nada_si_no_esta_marcado(self):
        p = Param(10)
        dec = self.Dec({"a.weight": p}, False)
        with mock.patch.dict(sys.modules, {"torch": torch_falso(self.vacios)}):
            self.f(dec, "a.weight")
        self.assertEqual(p.data, "grande")
        self.assertEqual(dec.pedidos, [])

    def test_un_buffer_se_ignora(self):
        dec = self.Dec({}, True)
        with mock.patch.dict(sys.modules, {"torch": torch_falso(self.vacios)}):
            self.f(dec, "rotary.inv_freq")   # no es parámetro: no falla ni toca nada
        self.assertEqual(self.vacios, [])

    def test_un_decoder_sin_marca_no_se_toca(self):
        with mock.patch.dict(sys.modules, {"torch": torch_falso(self.vacios)}):
            self.f(types.SimpleNamespace(), "x")
        self.assertEqual(self.vacios, [])


class AyudaTorch(unittest.TestCase):
    """_cb_ahorro_liberar_decoder: la red de seguridad por si el decoder no se pudo pasar antes."""
    def setUp(self):
        os.environ.pop("CB_SIN_AHORRO", None)
        self.log = FalsoLogger()
        self.ns = {"logger": self.log}
        exec(compile(MA.AYUDA_INIT, "ayuda_init", "exec"), self.ns)
        self.f = self.ns["_cb_ahorro_liberar_decoder"]
        self.vacios = []
        self.vaciada = []
        self.torch = torch_falso(self.vacios, self.vaciada)

    def tearDown(self):
        os.environ.pop("CB_SIN_AHORRO", None)

    def modelo(self, params):
        dec = types.SimpleNamespace(parameters=lambda: iter(params))
        return types.SimpleNamespace(decoder=dec)

    def test_libera_los_parametros_y_vacia_la_cache(self):
        ps = [Param(1_000_000_000), Param(500_000_000), Param(0)]
        with mock.patch.dict(sys.modules, {"torch": self.torch}):
            self.f(self.modelo(ps))
        self.assertEqual([p.data for p in ps], ["vacio", "vacio", "grande"])   # el de 0 elementos ni se toca
        self.assertEqual(self.vacios, [(0, "f32", "mps"), (0, "f32", "mps")])
        self.assertEqual(self.vaciada, [1])
        self.assertEqual(len(self.log.info_), 1)
        self.assertIn("6.0 GB", self.log.info_[0])
        self.assertEqual(self.log.warn_, [])

    def test_si_ya_estaba_liberada_no_hace_nada(self):
        ps = [Param(10), Param(20)]
        for p in ps:
            p.data = "vacio"
        with mock.patch.dict(sys.modules, {"torch": self.torch}):
            self.f(self.modelo(ps))
        self.assertEqual(self.vacios, [])
        self.assertEqual(self.vaciada, [])
        self.assertEqual(self.log.info_ + self.log.warn_, [])

    def test_desactivado_no_libera(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        ps = [Param(10)]
        with mock.patch.dict(sys.modules, {"torch": self.torch}):
            self.f(self.modelo(ps))
        self.assertEqual(ps[0].data, "grande")
        self.assertEqual(self.log.info_, [])

    def test_sin_decoder_no_hace_nada(self):
        with mock.patch.dict(sys.modules, {"torch": self.torch}):
            self.f(types.SimpleNamespace())
        self.assertEqual(self.log.info_ + self.log.warn_, [])

    def test_si_algo_falla_avisa_pero_no_rompe_la_carga(self):
        def malo():
            raise RuntimeError("boom")
        modelo = types.SimpleNamespace(decoder=types.SimpleNamespace(parameters=malo))
        with mock.patch.dict(sys.modules, {"torch": self.torch}):
            self.f(modelo)   # no lanza
        self.assertEqual(len(self.log.warn_), 1)
        self.assertIn("boom", self.log.warn_[0])
        self.assertEqual(self.log.info_, [])

    def test_si_vaciar_la_cache_falla_se_libera_igual(self):
        def mala():
            raise RuntimeError("sin mps")
        ps = [Param(10)]
        with mock.patch.dict(sys.modules, {"torch": torch_falso(self.vacios, empty_cache=mala)}):
            self.f(self.modelo(ps))
        self.assertEqual(ps[0].data, "vacio")
        self.assertEqual(len(self.log.info_), 1)
        self.assertEqual(self.log.warn_, [])


class AyudaVAE(unittest.TestCase):
    """Las dos ayudas del VAE: ventana pequeña (mismo audio) y caché de MLX suelta antes de decodificar."""
    def setUp(self):
        for k in ("CB_SIN_AHORRO", "CB_VAE_CHUNK", "CB_VAE_OVERLAP"):
            os.environ.pop(k, None)
        self.log = FalsoLogger()
        self.ns = {"logger": self.log}
        exec(compile(MA.AYUDA_VAE, "ayuda_vae", "exec"), self.ns)
        self.ventana = self.ns["_cb_ahorro_vae_ventana"]
        self.limpiar = self.ns["_cb_ahorro_vae_limpiar"]

    def tearDown(self):
        for k in ("CB_SIN_AHORRO", "CB_VAE_CHUNK", "CB_VAE_OVERLAP"):
            os.environ.pop(k, None)

    def test_por_defecto_64_con_16_de_solape_y_lo_cuenta_una_vez(self):
        self.assertEqual(self.ventana(512, 64), (64, 16))
        self.assertEqual(self.ventana(192, 64), (64, 16))   # el motor nunca baja de 192/64
        self.assertEqual(len(self.log.info_), 1)
        self.assertIn("64/16", self.log.info_[0])

    def test_nunca_agranda_la_ventana_del_motor(self):
        self.assertEqual(self.ventana(48, 16), (48, 16))
        self.assertEqual(self.ventana(64, 16), (64, 16))
        self.assertEqual(self.log.info_, [])   # sin cambios no hay aviso

    def test_la_ventana_se_puede_pedir_por_variable(self):
        os.environ["CB_VAE_CHUNK"], os.environ["CB_VAE_OVERLAP"] = "128", "32"
        self.assertEqual(self.ventana(512, 64), (128, 32))

    def test_valores_raros_se_ignoran_y_se_deja_lo_del_motor(self):
        for chunk, solape in (("abc", "24"), ("96", "x"), ("96", "8"), ("96", "48"), ("64", "32"), ("63", "16"), ("32", "16"), ("-5", "24"), ("64", "15")):
            os.environ["CB_VAE_CHUNK"], os.environ["CB_VAE_OVERLAP"] = chunk, solape
            self.assertEqual(self.ventana(512, 64), (512, 64), (chunk, solape))

    def test_desactivado_deja_lo_del_motor(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        self.assertEqual(self.ventana(512, 64), (512, 64))
        self.assertEqual(self.log.info_, [])

    def test_la_zancada_es_positiva_y_el_solape_cubre_el_campo_receptivo(self):
        c, o = self.ventana(512, 64)
        self.assertGreater(c - 2 * o, 0)
        self.assertGreaterEqual(o, 9)   # el decoder ve ±8,3 frames: con menos solape el audio dejaría de salir igual
        self.assertGreaterEqual(o, 16)  # y 16 es el mínimo medido (diferencia de 3e-6, por debajo del suelo de 16 bits)

    def test_limpiar_suelta_la_cache_y_lo_cuenta(self):
        llamadas, vaciada = [], []
        mx = types.SimpleNamespace(get_cache_memory=lambda: (llamadas.append("cache"), 3_500_000_000)[1], clear_cache=lambda: llamadas.append("clear"))
        with mock.patch.dict(sys.modules, {"torch": torch_falso([], vaciada)}):
            self.limpiar(mx)
        self.assertEqual(llamadas, ["cache", "clear"])
        self.assertIn("3.5 GB", self.log.info_[0])
        self.assertEqual(self.log.warn_, [])
        self.assertEqual(vaciada, [1])   # y la caché de la GPU de PyTorch también

    def test_limpiar_desactivado_no_toca_nada(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        llamadas, vaciada = [], []
        mx = types.SimpleNamespace(get_cache_memory=lambda: llamadas.append("cache"), clear_cache=lambda: llamadas.append("clear"))
        with mock.patch.dict(sys.modules, {"torch": torch_falso([], vaciada)}):
            self.limpiar(mx)
        self.assertEqual(llamadas, [])
        self.assertEqual(vaciada, [])

    def test_limpiar_si_falla_avisa_pero_no_rompe_la_decodificacion(self):
        def mala():
            raise RuntimeError("sin metal")
        vaciada = []
        with mock.patch.dict(sys.modules, {"torch": torch_falso([], vaciada)}):
            self.limpiar(types.SimpleNamespace(get_cache_memory=mala, clear_cache=mala))   # no lanza
        self.assertEqual(len(self.log.warn_), 1)
        self.assertIn("sin metal", self.log.warn_[0])
        self.assertEqual(self.log.info_, [])
        self.assertEqual(vaciada, [1])   # aunque falle la de MLX, la de PyTorch se suelta igualmente

    def test_si_la_cache_de_la_gpu_de_pytorch_no_se_puede_soltar_no_pasa_nada(self):
        def mala():
            raise RuntimeError("sin mps")
        mx = types.SimpleNamespace(get_cache_memory=lambda: 1_000_000_000, clear_cache=lambda: None)
        with mock.patch.dict(sys.modules, {"torch": torch_falso([], empty_cache=mala)}):
            self.limpiar(mx)   # no lanza ni avisa: es un extra
        self.assertEqual(self.log.warn_, [])
        self.assertEqual(len(self.log.info_), 1)
        with mock.patch.dict(sys.modules, {"torch": None}):   # sin PyTorch instalado (import falla)
            self.limpiar(mx)
        self.assertEqual(self.log.warn_, [])


class AyudaBF16(unittest.TestCase):
    """_cb_ahorro_bf16: las piezas de PyTorch pasan a bf16 solo en mps y solo si el decoder va a trabajar en MLX."""
    def setUp(self):
        for k in ("CB_SIN_AHORRO", "CB_MPS_FP32"):
            os.environ.pop(k, None)
        self.log = FalsoLogger()
        self.ns = {"logger": self.log}
        exec(compile(MA.AYUDA_ORQ, "ayuda_orq", "exec"), self.ns)
        self.f = self.ns["_cb_ahorro_bf16"]

    def tearDown(self):
        for k in ("CB_SIN_AHORRO", "CB_MPS_FP32"):
            os.environ.pop(k, None)

    def test_en_mps_con_mlx_dice_si_y_lo_cuenta(self):
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
            self.assertIs(self.f("mps", True), True)
        self.assertEqual(len(self.log.info_), 1)
        self.assertIn("bf16", self.log.info_[0])
        self.assertEqual(self.log.warn_, [])

    def test_en_otros_dispositivos_no_toca_nada(self):
        for dev in ("cuda", "cpu", "xpu", "rocm", None):
            with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
                self.assertIs(self.f(dev, True), False, dev)
        self.assertEqual(self.log.info_, [])

    def test_si_el_decoder_no_va_a_ir_en_mlx_todo_sigue_en_fp32(self):
        for usar in (False, None, 0):
            with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
                self.assertIs(self.f("mps", usar), False, usar)
        self.assertEqual(self.log.info_, [])

    def test_si_mlx_no_esta_disponible_sigue_en_fp32(self):
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=False)):
            self.assertIs(self.f("mps", True), False)
        self.assertEqual(self.log.info_, [])

    def test_si_no_se_puede_ni_comprobar_mlx_sigue_en_fp32(self):
        mods = modulos_mlx(disponible=True)
        def rota():
            raise RuntimeError("mlx roto")
        mods["acestep.models.mlx"].mlx_available = rota
        with mock.patch.dict(sys.modules, mods):
            self.assertIs(self.f("mps", True), False)
        with mock.patch.dict(sys.modules, {"acestep": None, "acestep.models": None, "acestep.models.mlx": None}):   # el paquete ni se puede importar
            self.assertIs(self.f("mps", True), False)
        self.assertEqual(self.log.info_ + self.log.warn_, [])

    def test_se_puede_volver_a_fp32_con_la_variable(self):
        os.environ["CB_MPS_FP32"] = "1"
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
            self.assertIs(self.f("mps", True), False)
        self.assertEqual(self.log.info_, [])
        os.environ["CB_MPS_FP32"] = "0"   # solo «1» lo desactiva
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
            self.assertIs(self.f("mps", True), True)

    def test_desactivado_del_todo_con_la_variable_general(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=True)):
            self.assertIs(self.f("mps", True), False)
        self.assertEqual(self.log.info_, [])


def modulos_mlx(disponible=True, from_config=None, convert=None):
    """Módulos «acestep.models.mlx…» de mentira (el motor real no se importa)."""
    def paquete(nombre):
        m = types.ModuleType(nombre)
        m.__path__ = []
        return m
    mlx = paquete("acestep.models.mlx")
    mlx.mlx_available = lambda: disponible
    dit_model = types.ModuleType("acestep.models.mlx.dit_model")
    dit_model.MLXDiTDecoder = types.SimpleNamespace(from_config=from_config or (lambda cfg: "decoder-mlx"))
    dit_convert = types.ModuleType("acestep.models.mlx.dit_convert")
    dit_convert.convert_and_load = convert or (lambda modelo, mlx_decoder: None)
    return {"acestep": paquete("acestep"), "acestep.models": paquete("acestep.models"), "acestep.models.mlx": mlx,
            "acestep.models.mlx.dit_model": dit_model, "acestep.models.mlx.dit_convert": dit_convert}


class Precarga(unittest.TestCase):
    """_cb_precargar_mlx_dit: el decoder se pasa a MLX antes de subir el modelo a la GPU."""
    def setUp(self):
        os.environ.pop("CB_SIN_AHORRO", None)
        self.log = FalsoLogger()
        ns = {"logger": self.log}
        exec(compile("class C:\n" + MA.METODO_INIT, "metodo_init", "exec"), ns)
        self.C = ns["C"]
        self.ps = [Param(100), Param(200)]
        self.dec = types.SimpleNamespace(parameters=lambda: iter(self.ps))

    def tearDown(self):
        os.environ.pop("CB_SIN_AHORRO", None)

    def objeto(self, usar=True):
        o = self.C()
        o.model = types.SimpleNamespace(decoder=self.dec)
        o.config = "cfg"
        if usar is not None:
            o._cb_usar_mlx = usar
        return o

    def test_pasa_el_decoder_y_lo_deja_listo_para_el_siguiente_paso(self):
        vio = {}
        def convert(modelo, mlx_decoder):
            vio["soltar_durante"] = modelo.decoder._cb_soltar   # durante la conversión el decoder está marcado para soltarse tensor a tensor
            vio["decoder"] = mlx_decoder
            for p in modelo.decoder.parameters():
                p.data = "vacio"
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(convert=convert)):
            o._cb_precargar_mlx_dit("mps")
        self.assertEqual(o._cb_mlx_decoder, "decoder-mlx")
        self.assertIs(vio["soltar_durante"], True)
        self.assertIs(self.dec._cb_soltar, False)   # y después ya no
        self.assertEqual(len(self.log.info_), 1)
        self.assertIn("Decoder pasado a MLX", self.log.info_[0])
        self.assertEqual(self.log.warn_, [])

    def test_no_hace_nada_si_no_es_mps(self):
        llamadas = []
        for dev in ("cuda", "cpu", "xpu"):
            o = self.objeto()
            with mock.patch.dict(sys.modules, modulos_mlx(convert=lambda m, d: llamadas.append(1))):
                o._cb_precargar_mlx_dit(dev)
            self.assertIsNone(o._cb_mlx_decoder)
        self.assertEqual(llamadas, [])

    def test_no_hace_nada_si_el_motor_no_va_a_usar_mlx(self):
        llamadas = []
        for usar in (False, None):   # el llamante pidió no usar MLX / el orquestador no dejó constancia (código de otra versión): por seguridad no se toca
            o = self.objeto(usar)
            with mock.patch.dict(sys.modules, modulos_mlx(convert=lambda m, d: llamadas.append(1))):
                o._cb_precargar_mlx_dit("mps")
            self.assertIsNone(o._cb_mlx_decoder)
        self.assertEqual(llamadas, [])

    def test_no_hace_nada_si_mlx_no_esta_disponible(self):
        llamadas = []
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(disponible=False, convert=lambda m, d: llamadas.append(1))):
            o._cb_precargar_mlx_dit("mps")
        self.assertIsNone(o._cb_mlx_decoder)
        self.assertEqual(llamadas, [])

    def test_desactivado_con_la_variable(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        llamadas = []
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(convert=lambda m, d: llamadas.append(1))):
            o._cb_precargar_mlx_dit("mps")
        self.assertIsNone(o._cb_mlx_decoder)
        self.assertEqual(llamadas, [])

    def test_si_falla_sin_haber_soltado_nada_se_sigue_como_siempre(self):
        def convert(modelo, mlx_decoder):
            raise ValueError("no cabe")
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(convert=convert)):
            o._cb_precargar_mlx_dit("mps")   # no lanza
        self.assertIsNone(o._cb_mlx_decoder)
        self.assertIs(self.dec._cb_soltar, False)
        self.assertEqual([p.data for p in self.ps], ["grande", "grande"])
        self.assertEqual(len(self.log.warn_), 1)
        self.assertIn("no cabe", self.log.warn_[0])

    def test_si_falla_a_medias_la_carga_falla_con_un_mensaje_claro(self):
        def convert(modelo, mlx_decoder):
            modelo.decoder.parameters().__next__().data = "vacio"   # ya se soltó un tensor…
            raise ValueError("boom")                                  # …y entonces falla
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(convert=convert)):
            with self.assertRaises(RuntimeError) as cm:
                o._cb_precargar_mlx_dit("mps")
        self.assertIn("a medias", str(cm.exception))
        self.assertIn("boom", str(cm.exception))
        self.assertIs(self.dec._cb_soltar, False)   # la marca no se queda puesta

    def test_si_no_puede_ni_prepararla_no_es_grave(self):
        def mala(cfg):
            raise KeyError("config rara")
        o = self.objeto()
        with mock.patch.dict(sys.modules, modulos_mlx(from_config=mala)):
            o._cb_precargar_mlx_dit("mps")
        self.assertIsNone(o._cb_mlx_decoder)
        self.assertEqual(len(self.log.warn_), 1)
        self.assertEqual([p.data for p in self.ps], ["grande", "grande"])


class Integrado(Base):
    """El código ya parcheado (sobre las copias mínimas) funcionando de verdad, con módulos de mentira alrededor."""
    def setUp(self):
        super().setUp()
        self.assertTrue(MA.aplicar(self.ace)["ok"])
        self.log = FalsoLogger()
        self.vacios, self.vaciada = [], []

    def modulos(self, **kw):
        m = modulos_mlx(**kw)
        m["loguru"] = types.SimpleNamespace(logger=self.log)
        m["torch"] = torch_falso(self.vacios, self.vaciada)
        return m

    def test_el_motor_usa_el_decoder_precargado_sin_volver_a_convertir(self):
        llamadas = []
        class MLXDec:
            def materialize_static_buffers(self):
                self.listo = True
        pre = MLXDec()
        with mock.patch.dict(sys.modules, self.modulos(convert=lambda m, d: llamadas.append(1))):
            mod = cargar(self.f_init, "init_parcheado_1")
            o = mod.MlxDitInitMixin()
            o.config, o.model = "cfg", types.SimpleNamespace(decoder=types.SimpleNamespace(parameters=lambda: iter([])))
            o._cb_mlx_decoder = pre
            self.assertTrue(o._init_mlx_dit())
        self.assertEqual(llamadas, [])   # no se vuelve a convertir
        self.assertIs(o.mlx_decoder, pre)
        self.assertTrue(pre.listo)
        self.assertTrue(o.use_mlx_dit)
        self.assertIsNone(o._cb_mlx_decoder)
        self.assertTrue(o._cb_decoder_sin_pytorch)

    def test_sin_precarga_convierte_como_siempre_y_suelta_la_copia_pytorch(self):
        llamadas = []
        class MLXDec:
            def materialize_static_buffers(self):
                pass
        ps = [Param(1_000_000_000)]
        with mock.patch.dict(sys.modules, self.modulos(from_config=lambda cfg: MLXDec(), convert=lambda m, d: llamadas.append(1))):
            mod = cargar(self.f_init, "init_parcheado_2")
            o = mod.MlxDitInitMixin()
            o.config, o.model = "cfg", types.SimpleNamespace(decoder=types.SimpleNamespace(parameters=lambda: iter(ps)))
            self.assertTrue(o._init_mlx_dit())
        self.assertEqual(llamadas, [1])
        self.assertEqual(ps[0].data, "vacio")   # la copia PyTorch de reserva se soltó
        self.assertFalse(getattr(o, "_cb_decoder_sin_pytorch", False))
        self.assertTrue(any("Copia PyTorch" in m for m in self.log.info_))

    def test_un_fallo_normal_sigue_devolviendo_false(self):
        def mala(cfg):
            raise KeyError("raro")
        with mock.patch.dict(sys.modules, self.modulos(from_config=mala)):
            mod = cargar(self.f_init, "init_parcheado_3")
            o = mod.MlxDitInitMixin()
            o.config, o.model = "cfg", types.SimpleNamespace(decoder=types.SimpleNamespace(parameters=lambda: iter([])))
            self.assertFalse(o._init_mlx_dit())
        self.assertFalse(o.use_mlx_dit)
        self.assertIsNone(o.mlx_decoder)

    def test_un_fallo_con_la_copia_pytorch_ya_soltada_no_se_traga(self):
        class MLXDec:
            def materialize_static_buffers(self):
                raise RuntimeError("memoria")
        with mock.patch.dict(sys.modules, self.modulos()):
            mod = cargar(self.f_init, "init_parcheado_4")
            o = mod.MlxDitInitMixin()
            o.config, o.model = "cfg", types.SimpleNamespace(decoder=types.SimpleNamespace(parameters=lambda: iter([])))
            o._cb_mlx_decoder = MLXDec()
            with self.assertRaises(RuntimeError) as cm:
                o._init_mlx_dit()
        self.assertIn("memoria", str(cm.exception))
        self.assertFalse(o.use_mlx_dit)        # el estado queda coherente aunque se lance el error
        self.assertIsNone(o.mlx_decoder)

    def test_el_cargador_pasa_el_decoder_antes_de_subir_el_modelo(self):
        reg = []
        mod = cargar(self.f_load, "load_parcheado")
        class Modelo:
            config = "cfg"
            def to(self, x):
                reg.append(("to", x))
                return self
            def eval(self):
                reg.append("eval")
        class L(mod.Loader):
            offload_to_cpu = False
            dtype = "f32"
            def cargar_modelo(self):
                return Modelo()
            def _sync_alignment_config(self):
                reg.append("sync")
            def _apply_cuda_bool_argsort_workaround(self):
                reg.append("workaround")
            def _cb_precargar_mlx_dit(self, device):
                reg.append(("precarga", device))
        L()._load_main_model_from_checkpoint(model_checkpoint_path="x", device="mps")
        self.assertEqual(reg, ["sync", "workaround", ("precarga", "mps"), ("to", "mps"), ("to", "f32"), "eval"])

    def test_el_orquestador_deja_constancia_de_si_se_usara_mlx(self):
        with mock.patch.dict(sys.modules, self.modulos()):
            mod = cargar(self.f_orq, "orq_parcheado")
            o = mod.Orq()
            self.assertEqual(o.initialize_service(use_mlx_dit=False), "ok")
            self.assertIs(o._cb_usar_mlx, False)
            o.initialize_service(use_mlx_dit=True)
            self.assertIs(o._cb_usar_mlx, True)

    def _dtype_orq(self, dispositivo, usar_mlx=True, mlx=True):
        """Lo que el orquestador parcheado deja en self.dtype para ese dispositivo (los tipos de PyTorch son de mentira: «f32», «bf16», «f16»)."""
        with mock.patch.dict(sys.modules, self.modulos(disponible=mlx)):
            mod = cargar(self.f_orq, "orq_parcheado_dtype")
            o = mod.Orq()
            o.dispositivo = dispositivo
            self.assertEqual(o.initialize_service(use_mlx_dit=usar_mlx), "ok")
        return o.dtype

    def test_en_el_mac_con_mlx_las_piezas_de_pytorch_van_en_bf16(self):
        self.assertEqual(self._dtype_orq("mps"), "bf16")
        self.assertTrue(any("bf16" in m for m in self.log.info_))

    def test_sin_mlx_o_sin_pedir_mlx_el_mac_sigue_en_fp32(self):
        self.assertEqual(self._dtype_orq("mps", usar_mlx=False), "f32")
        self.assertEqual(self._dtype_orq("mps", mlx=False), "f32")
        self.assertEqual(self.log.info_, [])

    def test_otros_dispositivos_conservan_su_tipo_de_siempre(self):
        self.assertEqual(self._dtype_orq("cuda"), "f16")   # la rama de CUDA del motor, intacta
        self.assertEqual(self._dtype_orq("xpu"), "bf16")   # xpu ya iba en bf16
        self.assertEqual(self._dtype_orq("cpu"), "f32")
        self.assertEqual(self.log.info_, [])               # y el ahorro no dice nada

    def test_con_la_variable_el_mac_vuelve_a_fp32(self):
        os.environ["CB_MPS_FP32"] = "1"
        try:
            self.assertEqual(self._dtype_orq("mps"), "f32")
        finally:
            os.environ.pop("CB_MPS_FP32", None)
        self.assertEqual(self.log.info_, [])

    def test_desactivado_el_orquestador_va_como_el_original(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        self.assertEqual(self._dtype_orq("mps"), "f32")

    def test_la_conversion_suelta_tensor_a_tensor_de_verdad(self):
        """convert_decoder_weights parcheado con un decoder y un mx de mentira: cada tensor se suelta justo después de convertirse y la fase de los buffers no falla."""
        reg = []
        class Tensor:
            def __init__(self, nombre):
                self.nombre = nombre
            def detach(self):
                return self
            def cpu(self):
                return self
            def float(self):
                return self
            def numpy(self):
                reg.append(("numpy", self.nombre))
                return types.SimpleNamespace(dtype="f32", nombre=self.nombre)
        params = {"a.weight": Param(10), "b.weight": Param(20)}
        class Dec:
            _cb_soltar = True
            def state_dict(self):
                d = {"a.weight": Tensor("a.weight"), "rotary_emb.inv_freq": Tensor("rotary"), "b.weight": Tensor("b.weight")}
                return d
            def get_parameter(self, k):
                if k not in params:
                    raise AttributeError(k)
                return params[k]
        class MX:
            float32, bfloat16 = "f32", "bf16"
            def array(self, x):
                reg.append(("mx.array", x.nombre, params.get(x.nombre).data if x.nombre in params else None))
                return FalsoArray("f32", None, [])
            def array_equal(self, a, b):
                return FalsoArray("bool", True, [])
            def eval(self, *a):
                pass
        mx_mod = types.ModuleType("mlx.core")
        mx_obj = MX()
        for k in ("array", "array_equal", "eval", "float32", "bfloat16"):
            setattr(mx_mod, k, getattr(mx_obj, k))
        mlx_pkg = types.ModuleType("mlx")
        mlx_pkg.core = mx_mod
        mlx_pkg.__path__ = []
        numpy_falso = types.ModuleType("numpy")
        numpy_falso.float32 = "f32"
        with mock.patch.dict(sys.modules, {"mlx": mlx_pkg, "mlx.core": mx_mod, "numpy": numpy_falso, "torch": torch_falso(self.vacios, self.vaciada)}):
            mod = cargar(self.f_conv, "conv_parcheado")
            ws = mod.convert_decoder_weights(types.SimpleNamespace(decoder=Dec()))
        self.assertEqual([k for k, _ in ws], ["a.weight", "b.weight"])   # el buffer rotary se salta, como en el original
        # cuando se convierte «a», «b» todavía está entero; y «a» ya se soltó
        self.assertIn(("mx.array", "a.weight", "grande"), reg)
        self.assertIn(("mx.array", "b.weight", "grande"), reg)
        self.assertEqual([params[k].data for k in ("a.weight", "b.weight")], ["vacio", "vacio"])
        self.assertLess(reg.index(("mx.array", "a.weight", "grande")), reg.index(("numpy", "b.weight")))

    def _vae(self, reg, cache=2_000_000_000):
        """Módulos de mentira que necesita el decodificador de audio parcheado."""
        mx = types.ModuleType("mlx.core")
        mx.get_cache_memory = lambda: (reg.append("cache"), cache)[1]
        mx.clear_cache = lambda: reg.append("clear")
        pkg = types.ModuleType("mlx")
        pkg.core, pkg.__path__ = mx, []
        mods = self.modulos()
        mods.update({"mlx": pkg, "mlx.core": mx, "tqdm": types.SimpleNamespace(tqdm=lambda it, **k: it)})
        return mods

    class Z:
        """Latentes de mentira: solo saben su longitud y qué ventana se les pide."""
        def __init__(self, n):
            self.shape = (1, n, 64)

        def __getitem__(self, idx):
            s = idx[1]
            return types.SimpleNamespace(shape=(1, s.stop - s.start, 64), ventana=(s.start, s.stop))

    def test_el_vae_decodifica_en_ventanas_pequenas_que_cubren_todo(self):
        with mock.patch.dict(sys.modules, self._vae([])):
            mod = cargar(self.f_vae, "vae_parcheado_1")
            ventanas = mod.MlxVaeDecodeNativeMixin()._mlx_decode_single(self.Z(1500), decode_fn=lambda ch: ch.ventana)
        self.assertEqual(max(b - a for a, b in ventanas), 64)   # nunca más de 64 frames a la vez (antes 512)
        self.assertEqual(len(ventanas), 47)                     # zancada de 32: ceil(1500 / 32)
        self.assertEqual(ventanas[0][0], 0)
        self.assertEqual(ventanas[-1][1], 1500)
        for i, (a, b) in enumerate(ventanas):                   # cada trozo lleva 16 frames de solape a cada lado (salvo en los extremos) y contiene su parte central
            nucleo = (i * 32, min(i * 32 + 32, 1500))
            self.assertEqual((a, b), (max(0, nucleo[0] - 16), min(1500, nucleo[1] + 16)))
        self.assertTrue(any("64/16" in m for m in self.log.info_))

    def test_un_latente_corto_se_decodifica_de_una_vez(self):
        with mock.patch.dict(sys.modules, self._vae([])):
            mod = cargar(self.f_vae, "vae_parcheado_2")
            r = mod.MlxVaeDecodeNativeMixin()._mlx_decode_single(self.Z(60), decode_fn=lambda ch: ("directo", ch.shape[1]))
        self.assertEqual(r, ("directo", 60))

    def test_desactivado_el_vae_va_como_el_motor_original(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        with mock.patch.dict(sys.modules, self._vae([])):
            mod = cargar(self.f_vae, "vae_parcheado_3")
            ventanas = mod.MlxVaeDecodeNativeMixin()._mlx_decode_single(self.Z(1500), decode_fn=lambda ch: ch.ventana)
        self.assertEqual(max(b - a for a, b in ventanas), 512)
        self.assertEqual(len(ventanas), 4)                      # zancada de 384: ceil(1500 / 384)

    def test_el_vae_suelta_la_cache_de_mlx_antes_de_pasar_los_latentes_a_numpy(self):
        reg = []
        class Lat:
            def detach(self):
                return self
            def cpu(self):
                return self
            def float(self):
                return self
            def numpy(self):
                reg.append("numpy")
                return [0]
        with mock.patch.dict(sys.modules, self._vae(reg)):
            mod = cargar(self.f_vae, "vae_parcheado_4")
            self.assertEqual(mod.MlxVaeDecodeNativeMixin()._mlx_vae_decode(Lat()), [0])
        self.assertEqual(reg, ["cache", "clear", "numpy"])
        self.assertTrue(any("Caché de MLX soltada" in m and "2.0 GB" in m for m in self.log.info_))
        self.assertEqual(self.vaciada, [1])   # y la caché de la GPU de PyTorch, también antes de decodificar

    def test_desactivado_el_vae_no_toca_la_cache(self):
        os.environ["CB_SIN_AHORRO"] = "1"
        reg = []
        class Lat:
            def detach(self):
                return self
            cpu = float = detach
            def numpy(self):
                reg.append("numpy")
                return [0]
        with mock.patch.dict(sys.modules, self._vae(reg)):
            mod = cargar(self.f_vae, "vae_parcheado_5")
            mod.MlxVaeDecodeNativeMixin()._mlx_vae_decode(Lat())
        self.assertEqual(reg, ["numpy"])
        self.assertEqual(self.vaciada, [])


class MotorReal(unittest.TestCase):
    """SOLO LEE el motor real (si está en este Mac): avisa si una actualización del motor hizo que el parche ya no encaje."""
    @unittest.skipUnless(os.path.isdir(os.path.join(MA.ACE_DIR, "acestep")), "el motor de música no está en este equipo")
    def test_el_motor_real_encaja_o_ya_esta_puesto(self):
        e = MA.estado(MA.ACE_DIR)
        for rel, est in e["archivos"].items():
            self.assertIn(est, ("original", "aplicado", "actualizable"), f"{rel} es «{est}»: el motor cambió y el parche ya no encaja (hay que revisarlo)")
        if not e["aplicado"]:   # todavía sin poner (o de una versión anterior): el resultado de ponerlo tiene que compilar
            for rel, cambios in MA.CAMBIOS.items():
                ruta = os.path.join(MA.ACE_DIR, rel)
                txt = leer(ruta)
                if MA.MARCA in txt:
                    continue
                if "CB-AHORRO v" in txt:
                    txt = MA._original_guardado(ruta)
                    self.assertIsNotNone(txt, f"{rel} lleva un parche antiguo y no hay copia limpia del original")
                nuevo, motivo = MA._parchear(txt, cambios)
                self.assertIsNotNone(nuevo, motivo)
                self.assertTrue(MA._compila(nuevo, ruta))


if __name__ == "__main__":
    unittest.main(verbosity=2)

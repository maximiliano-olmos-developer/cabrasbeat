#!/usr/bin/env python3
"""CABRA BEATS PERSONAL · programa propio para crear música en tu Mac, sin la web, sin Vercel y sin abrir direcciones.
Motor de música (ACE-Step) + letras con IA local (Ollama) + biblioteca + subida a YouTube desde el Mac. Se abre en su propia ventana.
Uso: python3 scripts/cabra-beats-app.py   ·   Parar: python3 scripts/cabra-beats-app.py --parar"""
import tempfile, datetime, glob, hashlib, os, sys, json, time, threading, random, re, shutil, subprocess, importlib.util, secrets, socket, shlex
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
import urllib.request as ur

# En un Mac Apple (M1-M4) el programa debe ir SIEMPRE en modo nativo (arm64): en modo Intel/Rosetta las librerías no cargan y todo va lentísimo
import platform
if platform.machine() == "x86_64" and not os.environ.get("CABRA_ARM64"):
    try: _arm = subprocess.run(["sysctl", "-n", "hw.optional.arm64"], capture_output=True, text=True).stdout.strip() == "1"
    except Exception: _arm = False
    if _arm:
        os.environ["CABRA_ARM64"] = "1"; os.execv("/usr/bin/arch", ["/usr/bin/arch", "-arm64", sys.executable, os.path.abspath(__file__)] + sys.argv[1:])
# Si se abre con un Python sin Pillow (iconos del escritorio, la suite, el Dock…), se vuelve a lanzar solo con uno que sí lo tenga
try:
    from PIL import Image as _PILI  # noqa: F401  (carga de verdad la librería, no solo el nombre)
except Exception:
    if not os.environ.get("CABRA_REEXEC"):
        for _c in (os.path.expanduser("~/IslandCrewAI/ACE-Step-1.5/.venv/bin/python3"), "/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3", "/usr/bin/python3"):
            if os.path.realpath(_c) != os.path.realpath(sys.executable) and os.access(_c, os.X_OK) and subprocess.call([_c, "-c", "from PIL import Image"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) == 0:
                os.environ["CABRA_REEXEC"] = "1"; os.execv(_c, [_c, os.path.abspath(__file__)] + sys.argv[1:])
    sys.exit("Falta Pillow: ejecuta  python3 -m pip install --user Pillow")

AQUI = os.path.dirname(os.path.abspath(__file__)); RAIZ = os.path.normpath(os.path.join(AQUI, ".."))
DISCO_MIN_GB = float(os.environ.get("CB_DISCO_MIN_GB", "6"))      # con menos disco libre que esto NUNCA se enciende el motor: el Mac se quedaría sin memoria de apoyo y se atascaría
DISCO_CORTE_GB = float(os.environ.get("CB_DISCO_CORTE_GB", "3"))  # si mientras compone queda menos que esto, el guardián apaga el motor al instante
MOTOR_GB = float(os.environ.get("CB_MOTOR_GB", "10"))             # memoria que gasta el motor al componer (medido con el ahorro de memoria: 10 GB en una canción de 2 min; sin el ahorro, 12 GB)
MARGEN_DISCO_GB = float(os.environ.get("CB_MARGEN_DISCO_GB", "3.5"))   # colchón de disco sobre lo que se vuelca a la memoria de apoyo (medido con el ahorro: una canción de 1-2 min escribió 1,1-2,2 GB; con 3,5 sobran 0,5 GB aun si TODO lo que no cabe en la RAM fuese al disco)
REPOSO_S = float(os.environ.get("CB_MOTOR_REPOSO_S", "180"))      # el motor se apaga solo tras tantos segundos sin trabajar (libera ~9 GB; se enciende solo al crear)
TERMICA_CORTE = int(os.environ.get("CB_TERMICA_CORTE", "70"))      # si macOS frena la CPU por debajo de este % (calor), el guardián para la composición para que el Mac se enfríe
INFO =os.path.expanduser("~/IslandCrewAI/cabra-beats-app.json"); TOKEN = secrets.token_hex(16); T_INICIO = time.time()
MARCA_SALIDA = os.path.expanduser("~/IslandCrewAI/.cabra-salida-voluntaria")   # la crea «Salir» / «--parar»: así el vigilante sabe que cerraste tú el programa y no lo reabre
def marcar_salida():
    try: open(MARCA_SALIDA, "w").write(str(int(time.time())))
    except OSError: pass
def _cargar(nombre, fichero):
    spec = importlib.util.spec_from_file_location(nombre, os.path.join(AQUI, fichero)); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
cl = _cargar("cl", "cancion-local.py")     # modo local: quita las claves de la web del entorno
fm = _cargar("fm", "fabrica-musica.py")    # motor de música (ACE-Step)
pt = _cargar("pt", "portada-local.py"); vc = _cargar("vc", "video-clip.py")
# Motor «ligero»: sin el modelo de lenguaje del motor (esta app no lo usa: thinking=False) ocupa bastante menos memoria. Se arranca directamente, sin el script del motor (que fuerza ACESTEP_INIT_LLM=auto).
ACE_CMD_COMPLETO = cl.ACE_CMD; _PT = urlparse(cl.ACE_URL).port or 8001
# Ajustes extra del entorno del motor, NOMBRE=valor separados por espacios (por defecto ninguno). Medido: ACESTEP_OFFLOAD_DIT_TO_CPU=1 empeora el pico de disco en este Mac (3,26 GB de copia al subir el modelo a la GPU)
MOTOR_ENV = " ".join(t for t in os.environ.get("CB_MOTOR_ENV", "").split() if re.fullmatch(r"[A-Z][A-Z0-9_]*=[A-Za-z0-9_.:/-]*", t))
ACE_CMD_LIGERO = "bash -lc 'cd ~/IslandCrewAI/ACE-Step-1.5 && export PATH=$HOME/.local/bin:$HOME/.cargo/bin:$PATH ACESTEP_LM_BACKEND=mlx ACESTEP_INIT_LLM=false TOKENIZERS_PARALLELISM=false %s && (uv run acestep-api --host 127.0.0.1 --port %d || uv run --offline acestep-api --host 127.0.0.1 --port %d) >> ~/IslandCrewAI/acestep.log 2>&1'" % (MOTOR_ENV, _PT, _PT)
MODO_MOTOR = {"ligero": not os.environ.get("CB_MOTOR_CON_LM")}
cl.ACE_CMD = ACE_CMD_LIGERO if MODO_MOTOR["ligero"] else ACE_CMD_COMPLETO
# Ahorro de memoria del motor: el motor carga el decoder dos veces en fp32 (~12 GB) y con 17 GB de RAM el Mac vuelca el resto al disco interno. motor-ahorro.py lo recorta sin perder calidad
try: ma = _cargar("ma", "motor-ahorro.py")
except Exception as _e: ma = None; print("motor-ahorro.py no cargó:", _e, flush=True)
def ahorro_motor():
    """Pone (si falta) el ahorro de memoria en el clon del motor, SIEMPRE antes de encenderlo. Nunca rompe nada: si el motor no encaja, arranca como siempre."""
    if ma is None: return {"ok": False, "estado": "error", "msg": "motor-ahorro.py no está disponible.", "cambiados": []}
    try: r = ma.aplicar()
    except Exception as e: r = {"ok": False, "estado": "error", "msg": str(e)[:200], "cambiados": []}
    if r["estado"] in ("aplicado", "no-encaja", "error"): print(f"{time.strftime('%F %T')} Ahorro de memoria del motor: {r['msg']}", flush=True)
    return r
_asegurar_motor = cl.asegurar_acestep
def _asegurar_con_ahorro(*a, **k): ahorro_motor(); return _asegurar_motor(*a, **k)
cl.asegurar_acestep = _asegurar_con_ahorro   # todos los arranques del motor (crear, mejorar, reiniciar) pasan por aquí
ahorro_motor()   # y una vez al abrir el programa: así también queda puesto para cualquier otro arranque del motor
RVC = os.environ.get("RVC_DIR") or "/Volumes/T5 EVO/IslandCrewAI/herramientas/RVC-WebUI-MacOS"
VOZ_PY = os.path.join(RVC, ".venv", "bin", "python"); VOZ_SCRIPT = os.path.join(AQUI, "voz-clonada.py")
def voz_estado():
    if not os.path.isfile(VOZ_PY): return {"rvc": False, "modelos_ok": False, "voces": [], "demucs": False, "msg": "La herramienta de voz no está instalada en el disco T5 EVO."}
    try:
        r = subprocess.run([VOZ_PY, VOZ_SCRIPT, "estado"], capture_output=True, text=True, timeout=60, env={**os.environ, "RVC_DIR": RVC}); return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception as e: return {"rvc": False, "modelos_ok": False, "voces": [], "demucs": False, "msg": "No pude consultar la herramienta de voz: " + str(e)[:150]}
def nombre_voz(x): return re.sub(r"[^A-Za-z0-9_-]", "", str(x or "mivoz"))[:30] or "mivoz"
def trabajo_voz(j, p):
    try:
        orden = p.get("orden"); cmd = None; salida_final = None
        if not os.path.isfile(VOZ_PY): raise RuntimeError("La herramienta de voz no está instalada en el disco T5 EVO (carpeta herramientas/RVC-WebUI-MacOS).")
        if orden == "modelos": cmd = [VOZ_PY, VOZ_SCRIPT, "modelos"]
        elif orden == "demucs": cmd = [VOZ_PY, "-m", "pip", "install", "demucs", "soundfile"]
        elif orden == "entrenar":
            if not p.get("permiso"): raise RuntimeError("Marca la casilla de permiso: solo se clona tu voz o la de quien te lo haya autorizado.")
            nom = nombre_voz(p.get("nombre")); carp = os.path.join(SALIDA, "voces", nom, "audios")
            if not os.path.isdir(carp) or not os.listdir(carp): raise RuntimeError("Primero sube tus grabaciones (botón «Subir grabaciones»).")
            cmd = [VOZ_PY, VOZ_SCRIPT, "entrenar", "--nombre", nom, "--audios", carp, "--epocas", str(int(p.get("epocas") or 120))]
        elif orden == "mejorar":
            if not p.get("permiso"): raise RuntimeError("Marca la casilla de permiso: solo se mejora tu voz o la de quien te lo haya autorizado.")
            nom = nombre_voz(p.get("nombre")); carp = os.path.join(SALIDA, "voces", nom, "audios")
            if not os.path.isdir(carp) or not os.listdir(carp): raise RuntimeError("Esa voz no tiene grabaciones. Sube más audios con el mismo nombre de voz.")
            cmd = [VOZ_PY, VOZ_SCRIPT, "mejorar", "--nombre", nom, "--audios", carp, "--epocas", str(min(300, max(2, int(p.get("epocas") or 60))))]
        elif orden == "cantar":
            arch = os.path.basename(p.get("archivo") or ""); ent = os.path.join(SALIDA, arch); nom = nombre_voz(p.get("voz"))
            if not os.path.isfile(ent): raise RuntimeError("No encuentro esa canción.")
            salida_final = os.path.join(SALIDA, os.path.splitext(arch)[0] + f"-voz-{nom}.mp3")
            cmd = [VOZ_PY, VOZ_SCRIPT, "cantar", "--voz", nom, "--entrada", ent, "--salida", salida_final, "--tono", str(int(p.get("tono") or 0))]
        else: raise RuntimeError("Orden desconocida.")
        upd(j, fase="voz", pc=3, msg="Empezando…")
        pr = subprocess.Popen(cmd, cwd=RVC, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env={**os.environ, "RVC_DIR": RVC, "PYTORCH_ENABLE_MPS_FALLBACK": "1", "COPYFILE_DISABLE": "1", "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD": "1"}); ult = []
        for linea in pr.stdout:
            l = linea.strip(); ult = (ult + [l])[-12:]
            m = re.search(r"PASO (\d)/(\d)", l)
            if m: upd(j, pc=int(8 + 85 * (int(m.group(1)) - 1) / int(m.group(2))), msg=l)
            elif re.search(r"\d+ ?%", l): upd(j, msg=l[-90:])
            elif re.search(r"Epoch|epoch", l): upd(j, msg="Entrenando… " + l[-80:])
            j["log"] = ult
        rc = pr.wait()
        try: subprocess.run([VOZ_PY, VOZ_SCRIPT, "limpiar"], capture_output=True, timeout=120, env={**os.environ, "RVC_DIR": RVC})
        except Exception: pass
        if rc != 0: raise RuntimeError("Falló: " + " | ".join(x for x in ult if x)[-300:])
        if orden == "cantar" and salida_final and os.path.isfile(salida_final):
            d = lib_leer(); base = next((x for x in d if x.get("archivo") == arch), {"titulo": os.path.splitext(arch)[0], "estilo": "", "idioma": ""}); e = {k: v for k, v in base.items() if k not in ("youtube", "portada", "portada_yt", "portada_ok", "portada_v", "numero", "licencia", "pieza", "sha256", "duracion_seg")}
            e.update(archivo=os.path.basename(salida_final), titulo=(base.get("titulo") or "") + f" (voz {nombre_voz(p.get('voz'))})", creada=time.strftime("%Y-%m-%d %H:%M"), youtube=None); completar_registro(e); d.insert(0, e); lib_guardar(d)
        upd(j, fase="listo", pc=100, ok=True, msg={"modelos": "Modelos de voz descargados.", "demucs": "Separador de voz instalado.", "entrenar": "¡Tu voz está creada! Ya puedes cantar con ella.", "cantar": "Listo: canción con tu voz en la biblioteca."}.get(orden, "Listo."))
    except BaseException as ex: upd(j, fase="fallo", ok=False, msg=msg_error(ex))
    finally: ACTIVO["voz"] = None
_YT = {}
def yt():
    if "m" not in _YT: _YT["m"] = _cargar("yt", "youtube-subir.py")
    return _YT["m"]
SALIDA = fm.SALIDA
CAT = _cargar("ec", "estilos-catalogo.py").catalogo()
ESTILOS = cl.ESTILOS; IDIOMAS = cl.IDIOMAS
ANIMOS = ["happy", "melancholic", "romantic", "epic", "dreamy", "dark", "nostalgic", "festive", "chill", "angry"]
INSTR = ["acoustic guitar", "electric guitar", "piano", "strings", "brass", "synth", "808 bass", "drums", "flute", "accordion", "timple", "congas"]
TEMAS = ["el mar de Corralejo al amanecer", "una noche de verano en Fuerteventura", "los amigos de siempre", "el viento que no para", "volver a casa", "las dunas y la luna", "un amor de temporada", "el barrio que no duerme", "empezar de cero", "la guagua de las seis", "el sabor del pescado fresco", "bailar sin pensar en mañana"]
TITULOS = ["Sal en la piel", "Viento de dunas", "Mi isla, mi ritmo", "Luna de Corralejo", "Sin prisa y sin freno", "Guagua de medianoche", "Cabras en la azotea", "Mar de fondo", "Otra vez septiembre", "Calma chicha"]

def lib_ruta(): return os.path.join(SALIDA, "biblioteca-local.json")
def lib_leer():
    try: return json.load(open(lib_ruta(), encoding="utf8"))
    except Exception: return []
def lib_guardar(d):
    os.makedirs(SALIDA, exist_ok=True); tmp = lib_ruta() + ".tmp"; json.dump(d, open(tmp, "w", encoding="utf8"), ensure_ascii=False, indent=1); os.replace(tmp, lib_ruta())
def t5_ok(): return (not SALIDA.startswith("/Volumes/")) or os.path.isdir("/".join(SALIDA.split("/")[:3]))

_NL = threading.Lock()
def siguiente_numero():
    """Serie propia del Mac (letra M) para no chocar con los números de la web: ICO-2026-M00001 / ICL-2026-M00001."""
    with _NL:
        f = os.path.join(SALIDA, "contador-local.json")
        try: n = int(json.load(open(f)).get("n", 0)) + 1
        except Exception: n = 1
        os.makedirs(SALIDA, exist_ok=True); json.dump({"n": n}, open(f, "w")); a = time.strftime("%Y")
        return n, f"ICO-{a}-M{n:05d}", f"ICL-{a}-M{n:05d}"
def duracion_seg(ruta):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", ruta], capture_output=True, text=True, timeout=30); return int(float(r.stdout.strip()))
    except Exception: pass
    try:
        import wave
        with wave.open(ruta) as w: return int(w.getnframes() / w.getframerate())
    except Exception: return 0
def mmss(x): return f"{int(x)//60}:{int(x)%60:02d}"
def huella_sha(ruta):
    import hashlib; h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()
JOBS = {}; JLOCK = threading.Lock(); ACTIVO = {"video": None, "crear": None, "yt": None, "portada": None, "voz": None, "mejorar": None, "sistema": None}
def nuevo_job(tipo):
    jid = secrets.token_hex(4); JOBS[jid] = {"id": jid, "tipo": tipo, "fase": "preparando", "pc": 1, "msg": "Empezando…", "ok": None, "res": None, "t0": time.time(), "t": time.time()}; return JOBS[jid]
def upd(j, **k): j["t"] = time.time(); j.update(k)   # «t» = última vez que el trabajo avanzó (sirve para detectar los atascados)
def msg_error(e):
    if isinstance(e, SystemExit): return str(e.code) if e.code not in (None, 0) else "Se interrumpió el proceso."
    if isinstance(e, subprocess.CalledProcessError):   # nunca se le enseña al usuario el comando entero con rutas: se dice qué programa falló y, si se sabe, por qué
        cmd = e.cmd; err = e.stderr if e.stderr is not None else getattr(e, "output", None)
        if isinstance(cmd, str):
            try: cmd = shlex.split(cmd)
            except ValueError: cmd = cmd.split()
        if not isinstance(cmd, (list, tuple)) or not cmd: cmd = ["un programa"]
        if isinstance(err, bytes): err = err.decode("utf8", "replace")
        lin = [x.strip() for x in str(err or "").splitlines() if x.strip()]
        return f"Falló un paso de audio ({os.path.basename(str(cmd[0]))}, código {e.returncode})" + (": " + lin[-1][:160] if lin else ". Vuelve a pulsar Crear; si se repite, mira ~/IslandCrewAI/cabra-beats-app.log")
    return str(e)[:300] or e.__class__.__name__

_OL = threading.Lock()
def modelo():
    with _OL: return cl.modelo_ollama()
def ollama_gen(prompt, temp=0.9):
    mod = modelo()
    r = json.load(ur.urlopen(ur.Request(cl.OLLAMA + "/api/generate", json.dumps({"model": mod, "prompt": prompt, "stream": False, "options": {"temperature": temp}}).encode(), {"Content-Type": "application/json"}), timeout=600))
    return (r.get("response") or "").strip()
LETRAS_F = os.path.join(SALIDA, "letras-usadas.json")
def lineas_huella(letra):
    out = set()
    for l in str(letra or "").splitlines():
        l = l.strip()
        if not l or l.startswith("["): continue
        n = re.sub(r"[^a-z0-9áéíóúñü ]", "", l.lower()); n = re.sub(r"\s+", " ", n).strip()
        if len(n) >= 12: out.add(hashlib.md5(n.encode()).hexdigest()[:12])
    return out
LETRAS_L = threading.Lock()
def _reg_leer():
    """Registro permanente de letras (letras-usadas.json): lista de {titulo, h (huellas), fecha, archivo?, youtube?}."""
    try: d = json.load(open(LETRAS_F, encoding="utf8"))
    except BaseException: return []
    return [x for x in d if isinstance(x, dict)] if isinstance(d, list) else []
def _reg_guardar(d):
    tmp = LETRAS_F + ".tmp"
    with open(tmp, "w", encoding="utf8") as f: json.dump(d, f)
    os.replace(tmp, LETRAS_F)
def _parecidas(a, b): return bool(a) and bool(b) and len(a & b) / max(1, min(len(a), len(b))) >= 0.3   # misma regla en todas las comprobaciones de letras
def letras_previas():
    """Todas las letras ya creadas: biblioteca + registro permanente (sobrevive aunque borres la canción)."""
    res = [(x.get("titulo", ""), set(x.get("h") or [])) for x in _reg_leer()]
    try: res += [(x.get("titulo", ""), lineas_huella(x.get("letra"))) for x in lib_leer() if x.get("letra")]
    except BaseException: pass
    return res
def letra_repetida(letra):
    """Título de una canción ya creada con una letra igual o muy parecida (se usa para que la IA nunca repita una letra suya). None si es nueva."""
    a = lineas_huella(letra)
    if len(a) < 3: return None
    for t, b in letras_previas():
        if _parecidas(a, b): return t or "otra canción"
    return None
def registrar_letra(titulo, letra, archivo=""):
    """Apunta la letra en el registro permanente. Solo se llama con la canción YA creada y guardada: un intento que falla (memoria, disco, motor) no gasta la letra."""
    h = sorted(lineas_huella(letra))
    if not h: return
    with LETRAS_L:
        try:
            d = _reg_leer(); d.append({"titulo": titulo, "h": h, "fecha": time.strftime("%Y-%m-%d %H:%M"), **({"archivo": archivo} if archivo else {})}); _reg_guardar(d)
        except BaseException: pass
def letra_publicada(letra, excepto=""):
    """Título de una canción YA PUBLICADA en YouTube con una letra igual o muy parecida (o None). Es lo único que no se deja repetir: YouTube sanciona el contenido repetido del canal.
    «excepto» = el archivo de la canción que se está subiendo, para que no choque consigo misma (p. ej. al subir también su videoclip)."""
    a = lineas_huella(letra)
    if len(a) < 3: return None
    for x in _reg_leer():
        if x.get("youtube") and not (excepto and x.get("archivo") == excepto) and _parecidas(a, set(x.get("h") or [])): return x.get("titulo") or "otra canción"
    try: lib = lib_leer()
    except BaseException: lib = []
    for e in lib:
        if e.get("youtube") and e.get("letra") and not (excepto and e.get("archivo") == excepto) and _parecidas(a, lineas_huella(e["letra"])): return e.get("titulo") or "otra canción"
    return None
def marcar_letra_publicada(titulo, letra, archivo=""):
    """Al subir una canción a YouTube se anota su letra como publicada: sigue protegida aunque luego borres la canción de la biblioteca."""
    h = sorted(lineas_huella(letra))
    if not h: return
    with LETRAS_L:
        try:
            d = _reg_leer(); hs = set(h); hallado = False
            for x in d:   # solo entradas sin dueño conocido o de esta misma canción: otra canción hecha con la misma letra y sin subir sigue sin estar publicada
                if _parecidas(hs, set(x.get("h") or [])) and (not x.get("archivo") or x.get("archivo") == archivo):
                    x["youtube"] = True; hallado = True
                    if archivo: x["archivo"] = archivo
            if not hallado: d.append({"titulo": titulo, "h": h, "fecha": time.strftime("%Y-%m-%d %H:%M"), "youtube": True, **({"archivo": archivo} if archivo else {})})
            _reg_guardar(d)
        except BaseException: pass
ANGULOS = ["empieza en mitad de una escena concreta", "cuenta una anécdota con nombre propio y un detalle único", "usa una metáfora inesperada del mar, la montaña o la cocina", "alterna recuerdo y presente", "dirígete a la persona en segunda persona con humor", "usa un objeto cotidiano como símbolo central", "empieza con una pregunta y respóndela en el estribillo", "cuéntala como una carta"]
STOP = {"es": "el la los las que de y en un una por con para mi tu es no se lo me te del al como pero más cuando", "en": "the and you my your is are to of in it on that with for me be was this all", "de": "der die das und ich du nicht ist ein eine mit auf mich dich wir zu im den dem es sie wie",
        "it": "il la che di e un una non per con mi ti sei sono del della nel come ma più io tu", "pt": "o a os as que de e em um uma não com para meu teu é se do da no na como mas", "fr": "le la les et je tu ne pas est un une des du que qui dans pour avec mon ton sur"}
def idioma_dominante(letra, minimo=20):
    w = re.findall(r"[a-záéíóúàèìòùâêôãõçäöüßñ]+", re.sub(r"\[[^\]]*\]", " ", str(letra or "").lower()))
    if len(w) < minimo: return None, 1.0
    cuenta = {k: sum(1 for x in w if x in set(v.split())) for k, v in STOP.items()}
    k = max(cuenta, key=cuenta.get); seg = sorted(cuenta.values())[-2]
    return k, (cuenta[k] / (cuenta[k] + seg)) if cuenta[k] else 0.0
def letra_en_idioma(l, idioma):
    """True si la letra está en el idioma pedido (sin estrofas en otro idioma)."""
    if idioma not in STOP: return True
    k, prop = idioma_dominante(l)
    if k is None: return True
    if k != idioma: return False
    for bloque in re.split(r"\n\s*\[", str(l)):   # cada estrofa también en ese idioma
        kb, pb = idioma_dominante(bloque, 8)
        if kb and kb != idioma and pb > 0.62: return False
    return True
def letra_unica(titulo, estilo, idioma, tema, dur, upd_=None, ctx=None):
    """Nunca devuelve una letra igual o parecida a una ya creada: reintenta con otro ángulo hasta 6 veces."""
    previas = [t for t, _ in letras_previas() if t][-10:]; otra_lengua = ""
    for i in range(6):
        extra = f" Enfoque obligatorio: {random.choice(ANGULOS)}. La letra debe ser completamente nueva y distinta a estas ya existentes: {', '.join(previas)}." if i or previas else ""
        if i and not otra_lengua: pass
        l = ia_letra(titulo, estilo, idioma, (tema or "") + extra + otra_lengua, dur, ctx)
        if not letra_en_idioma(l, idioma):
            otra_lengua = f" OBLIGATORIO: la letra ENTERA (todas las estrofas, estribillo y puente) en {IDIOMAS.get(idioma, idioma)}, ni una sola línea en otro idioma."
            if upd_: upd_(i)
            continue
        if not letra_repetida(l): return l
        if upd_: upd_(i)
    raise RuntimeError("La IA me ha devuelto letras muy parecidas a otras que ya existen y por seguridad no las uso (YouTube no admite contenido repetido). Pulsa Crear otra vez o cambia el tema.")
TIPOS_NEGOCIO = ["Restaurante", "Bar", "Cafetería", "Coffee shop con CBD", "Bar de copas", "Heladería", "Panadería", "Hotel o apartamentos", "Peluquería o barbería", "Gimnasio", "Taller", "Inmobiliaria", "Tienda", "Clínica o centro de estética", "Evento o festival", "Otro negocio"]
def letra_jingle(p):
    neg = (p.get("negocio") or "").strip(); tipo = p.get("tipo") or "negocio"; zona = (p.get("zona") or "").strip(); ofrece = (p.get("ofrece") or "").strip(); esl = (p.get("eslogan") or "").strip(); cta = (p.get("cta") or "").strip()
    dur = int(p.get("duracion") or 15); idioma = p.get("idioma") or "es"; tono = p.get("tono") or "alegre y cercano"; lineas = {20: "4 a 5", 30: "6 a 8", 45: "10 a 12"}.get(dur, "6 a 8")
    if not neg: raise RuntimeError("Escribe el nombre del negocio.")
    permitido = " ".join([neg, zona, ofrece, esl, cta]).lower(); previas = [t for t, _ in letras_previas() if t][-8:]
    for i in range(5):
        pr = (f"Eres un creador de jingles publicitarios que venden. Escribe la letra de un jingle de {dur} segundos para «{neg}» ({tipo}{', en ' + zona if zona else ''}), en {IDIOMAS.get(idioma, idioma)}. Tono: {tono}.\n"
              f"Lo que ofrece (usa SOLO esto, no inventes nada más): {ofrece or 'no me han dado detalles: habla solo del ambiente y del nombre, sin inventar productos'}.\n"
              + (f"Eslogan a usar: «{esl}».\n" if esl else "Crea además un eslogan corto y memorable.\n")
              + (f"Cierra con esta llamada a la acción: {cta}.\n" if cta else "")
              + f"REGLAS: {lineas} líneas en total. Cada línea de 5 a 7 sílabas, con palabras sencillas y fáciles de pronunciar al cantar (nada de palabras largas ni trabalenguas), rimas en pareados (AABB) y un ritmo de tambor claro. Frase gancho de 3 a 5 palabras que se repite al menos dos veces (puede ser el eslogan). El nombre «{neg}» suena al menos 2 veces. Primera línea con gancho que suene a anuncio de radio. NO inventes precios, ofertas, descuentos, premios, números ni promesas: solo lo que te han dado. Sin nombres de artistas reales ni marcas ajenas. "
              + ("Puedes usar jerga canaria y española natural (mi niño, chacho, guagua…) sin exagerar. " if idioma == "es" else "") + (f"Que no se parezca a estas ya creadas: {', '.join(previas)}. " if previas else "")
              + "Etiquetas: [Verse] y [Chorus]. Devuelve SOLO la letra, sin comentarios.")
        t = ollama_gen(pr, 0.9 + 0.03 * i).strip(); t = re.sub(r"^```\w*\n|```$", "", t).strip()
        if "[" in t: t = t[t.index("["):]
        if "[" not in t: t = "[Chorus]\n" + t
        inventa = [x for x in re.findall(r"\d[\d.,]*|€|\$|%", t) if x.lower() not in permitido]
        if len(t) < 25 or inventa or letra_repetida(t): continue
        return t
    raise RuntimeError("No logré una letra de jingle nueva y sin datos inventados. Pulsa otra vez o añade más detalles de lo que ofrece el negocio.")
def es_borrador(t):
    t = (t or "").strip(); return bool(t) and "[" not in t and len(t.splitlines()) < 8
def ia_titulo_de(idea, estilo, idioma):
    try:
        t = ollama_gen(f"Escribe UN título de canción comercial, corto (máximo 6 palabras), pegadizo y original, en {IDIOMAS.get(idioma, idioma)}, para esta petición: «{idea[:400]}». Estilo {estilo}. Si menciona a una persona, puede incluir su nombre. Responde SOLO con el título, sin comillas.", 0.9)
        t = t.strip().split("\n")[0].strip(" \"«»'*.")
        if 3 <= len(t) <= 60: return t
    except BaseException: pass
    return ""
def norm_idioma(p):
    """«español de Argentina» = español + acento argentino."""
    if isinstance(p, dict) and p.get("idioma") == "es-ar":
        p["idioma"] = "es"; p["acento"] = "Argentine Rioplatense"
    return p


DIALECTOS = {"Argentine Rioplatense": "español rioplatense de Argentina (Buenos Aires): VOSEO verbal completo (vos tenés, querés, sabés, sos, mirá, venite, dale, decime), lunfardo natural y variado (laburo, guita, mina, pibe, chabón, bondi, birra, morfar, mango, gamba, posta, piola, copado, boliche, bardo, fiaca, quilombo, re- como intensificador), «che» solo de vez en cuando; giros y modismos porteños reales; NUNCA «tú», ni «guagua», ni expresiones de España, Canarias ni México", "Spanish from Spain": "español de España (tú, vale, tío, guay, molar)",
             "Canarian Spanish": "español canario (mi niño, chacho, guagua, fistro, ñoño, jerga canaria natural)", "Mexican": "español mexicano (güey, chido, neta, órale, padre; nada de jerga de España)",
             "Colombian": "español colombiano (parce, bacano, chévere, qué más; nada de jerga de España)", "British": "inglés británico (mate, innit, lads)", "American": "inglés americano",
             "Brazilian Portuguese": "português do Brasil", "European Portuguese from Portugal": "português de Portugal", "French": "français", "German": "Deutsch", "Italian": "italiano"}
ACENTO_EN = {"Argentine Rioplatense": "strong Buenos Aires porteño Rioplatense Spanish accent, 'sh' sound for ll and y, aspirated s, Italian-influenced sing-song intonation, clearly NOT Mexican, NOT Castilian and NOT neutral Latin American", "Spanish from Spain": "Castilian Spanish accent from Spain", "Canarian Spanish": "Canary Islands Spanish accent",
             "Mexican": "Mexican Spanish accent", "Colombian": "Colombian Spanish accent", "British": "British English accent", "American": "American English accent", "Italian": "Italian accent",
             "Brazilian Portuguese": "Brazilian Portuguese accent", "European Portuguese from Portugal": "European Portuguese accent", "French": "French accent", "German": "German accent"}
IDIOMA_EN = {"es": "Spanish", "es-ar": "Spanish", "en": "English", "it": "Italian", "de": "German", "pt": "Portuguese", "fr": "French"}
def es_rap(ids):
    t = " ".join([(CAT.get(str(i).lower()) or {}).get("nombre", str(i)) + " " + tags_base(i, str(i).lower()) for i in ids]).lower()
    return any(k in t for k in ("hip hop", "rap", "trap", "drill", "phonk", "cloud rap", "boom bap", "g-funk", "old school", "golden age", "crunk", "dirty south", "turntabl", "sample-based"))
GUIAS_FAM = {"Urbano y hip hop": "flow urbano, ritmo marcado, personalidad y actitud; frases con pegada rítmica", "Latino y tropical": "ritmo bailable, frases cortas con pegada rítmica, coros fáciles de corear, sabor y picardía",
             "Rock": "actitud, imágenes potentes, estribillo coreable tipo himno", "Electrónica": "pocas palabras, frases repetitivas e hipnóticas pensadas para un drop", "Raíces y folk": "narrativa con imágenes del paisaje y la gente, sencillez poética",
             "Reggae y mundo": "mensaje positivo, ritmo relajado, frases repetidas tipo mantra", "Jazz, soul y funk": "elegancia y swing, emoción en cada frase, vocabulario sofisticado", "Cine, clásica y ambiente": "poética, minimalista y evocadora"}
def guia_letra(ids):
    if es_rap(ids): return "RAP: versos densos con rimas internas, flow y punchlines; el hook cantado es corto y pegadizo. Que suene a rap de verdad, no a canción pop con rimas.", True
    f = (CAT.get(str(ids[0]).lower()) or {}).get("familia", ""); return GUIAS_FAM.get(f, ""), False
VOZ_SEXO = {"hombre": "male lead vocals", "mujer": "female lead vocals", "duo": "male and female duet vocals", "coro": "group choir vocals, gang vocals", "rap": "male rap vocals, rhythmic spoken flow", "susurro": "soft intimate whispered vocals"}
VOZ_GENERO = [(("flamenco", "rumba", "timple", "isa"), "passionate raw flamenco-style singing with melisma"), (("tango",), "dramatic expressive tango singing"), (("bolero", "balada", "ballad"), "tender emotional crooner vocals"),
              (("salsa", "merengue", "bachata", "cumbia", "vallenato", "mambo"), "tropical sonero-style vocals with backing chorus"), (("reggaeton", "perreo", "dembow", "dancehall", "latin trap"), "urban melodic vocals with autotune touch"),
              (("mariachi", "ranchera"), "powerful ranchera vibrato vocals"), (("soul", "motown", "gospel", "r&b", "neo soul"), "warm soulful gospel-tinged vocals with melismas"), (("jazz", "swing", "blues"), "smoky jazz club vocals"),
              (("rock", "punk", "grunge", "metal"), "gritty powerful rock vocals"), (("country", "folk", "bluegrass", "celtic"), "honest warm storytelling vocals"), (("electro", "house", "techno", "trance", "edm", "synthwave"), "processed airy electronic vocals"),
              (("reggae", "ska", "dub"), "laid-back reggae vocals with offbeat phrasing")]
def voz_caption(ids, p, rap):
    sexo = VOZ_SEXO.get(p.get("voz") or ""); txt = " ".join(tags_base(i, str(i).lower()) + " " + (CAT.get(str(i).lower()) or {}).get("nombre", "") for i in ids[:1]).lower(); gen = next((v for ks, v in VOZ_GENERO if any(k in txt for k in ks)), "")
    if rap and p.get("voz") in (None, "", "auto", "hombre", "rap"): return "male rap vocals, rhythmic rap flow with a sung hook"
    if rap and p.get("voz") == "mujer": return "female rap vocals, rhythmic flow with a sung hook"
    return ", ".join(x for x in [sexo, gen] if x)
def fon_arg(l):
    """Escribe la letra CANTADA como suena en Buenos Aires (ll/y → sh) para que el motor de música marque el acento. La letra mostrada y guardada no cambia."""
    out = []
    for ln in str(l or "").splitlines():
        if ln.strip().startswith("["): out.append(ln); continue
        x = re.sub(r"ll", "sh", ln); x = re.sub(r"Ll|LL", "Sh", x)
        x = re.sub(r"(?<=[aeiouáéíóú])y(?=[aeiouáéíóú])", "sh", x); x = re.sub(r"\by(?=[aeiouáéíóú])", "sh", x); x = re.sub(r"\bY(?=[aeiouáéíóú])", "Sh", x)
        out.append(x)
    return "\n".join(out)
def letra_cantada(letra, p, idioma):
    if idioma == "es" and (p.get("acento") or "") == "Argentine Rioplatense" and p.get("acento_fon", True) is not False and letra and "[instrumental]" not in str(letra).lower(): return fon_arg(letra)
    return letra
MODOS_EN = {"major": ("Ionian (major scale)", "major"), "natural minor": ("Aeolian (natural minor scale)", "minor"), "harmonic minor": ("harmonic minor scale with raised 7th, dramatic", "minor"), "melodic minor": ("melodic minor scale, jazzy and smooth", "minor"),
            "dorian": ("Dorian mode, minor with raised 6th, soulful and groovy", "minor"), "phrygian": ("Phrygian mode, minor with flat 2nd, dark and Spanish-tinged", "minor"), "lydian": ("Lydian mode, major with raised 4th, dreamy and bright", "major"),
            "mixolydian": ("Mixolydian mode, major with flat 7th, bluesy and rock", "major"), "locrian": ("Locrian mode, tense and unstable", "minor"), "major pentatonic": ("major pentatonic scale, open and folk-like", "major"),
            "minor pentatonic": ("minor pentatonic scale, raw and bluesy", "minor"), "blues": ("blues scale with blue notes", "minor"), "phrygian dominant": ("Phrygian dominant scale, flamenco, Spanish", "minor"),
            "double harmonic": ("double harmonic scale, Arabic and Eastern flavor", "minor"), "whole tone": ("whole tone scale, floating and dreamlike", "major")}
def texto_modo(p):
    m = MODOS_EN.get(p.get("modo") or "")
    if not m: return None, None
    raiz = (p.get("tono") or "").split(" ")[0]
    return (f"{raiz + ' ' if raiz else ''}{m[0]}", (f"{raiz} {m[1]}" if raiz else None))
_IDCHK = r'''
import sys, json, subprocess, tempfile, os
from faster_whisper import WhisperModel
f, dur = sys.argv[1], float(sys.argv[2]); m = WhisperModel("small", device="cpu", compute_type="int8"); res = []
for ini in [max(0, dur * k) for k in (0.03, 0.25, 0.5, 0.72, 0.88)]:
    t = tempfile.mktemp(suffix=".wav"); subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", str(ini), "-t", "18", "-i", f, "-ar", "16000", "-ac", "1", t])
    try:
        segs, info = m.transcribe(t, vad_filter=True); txt = " ".join(x.text for x in segs).strip()
        if len(txt) > 12: res.append([info.language, round(info.language_probability, 2), txt[:80]])
    finally: os.remove(t)
print(json.dumps(res))
'''
def idioma_cantado(ruta, idioma):
    """Escucha 5 trozos de la canción con un reconocedor de voz local y dice si se canta en otro idioma. (ok, detalle)"""
    try:
        d = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", ruta], capture_output=True, text=True).stdout.strip() or 0)
        r = subprocess.run(["/usr/bin/python3", "-W", "ignore", "-c", _IDCHK, ruta, str(d)], capture_output=True, text=True, timeout=400)
        res = json.loads(r.stdout.strip().splitlines()[-1])
        malos = [x for x in res if x[0] != idioma.split("-")[0] and x[1] >= 0.6]
        return (not malos), malos
    except Exception as e:
        return True, []      # sin reconocedor no se bloquea la creación
def canta_en(idioma, acc):
    L = IDIOMA_EN.get(idioma, idioma)
    return (f"lead vocals sung entirely in {L} from start to finish, every line in {L} with native {L} pronunciation, no other language, no English ad-libs" if idioma != "en" else "lead vocals sung entirely in English with native pronunciation") + (f", {acc}" if acc else "")
def dur_para_letra(letra, dur, rap=False):
    """Segundos que necesita la letra para cantarse entera sin que el motor rellene con frases inventadas en otro idioma."""
    lin = [x for x in str(letra or "").splitlines() if x.strip() and not x.strip().startswith("[")]
    return int(min(240, max(dur, 14 + len(lin) * (2.6 if rap else 3.6))))
def construir_caption(ids, pre, bpm, ex, inst, idioma, p):
    """Prompt para el motor de música: en inglés, con el género mandando, voz y acento concretos y calidad de estudio."""
    t0 = tags_base(ids[0], str(ids[0]).lower()); gen = t0.split(",")[0].strip(); rap = es_rap(ids); P = []
    if pre: P.append(pre)
    P.append(tags_combinados(ids))
    if not inst:
        P.append(voz_caption(ids, p, rap))
        acc = ACENTO_EN.get(p.get("acento") or "")
        P.append(canta_en(idioma, acc))
    else: P.append("instrumental, no vocals")
    P.append(", ".join(ex)); P.append(f"{bpm} BPM" if bpm else "")
    P.append("professional studio production, polished mix and master, rich dynamics, wide stereo image, award-winning quality")
    P.append(f"authentic {gen}" + ("" if gen.lower() in ("pop", "modern pop") else ", NOT generic pop"))
    return ". ".join(x for x in P if x)
def caption_final(ids, pre, bpm, ex, inst, idioma, p, letra, nombres):
    """Caption del productor (Gemini) + condiciones fijas de voz, acento, idioma y BPM; si Gemini no está, el método de siempre."""
    base = construir_caption(ids, pre, bpm, ex, inst, idioma, p)
    try:
        g = cl.caption_gemini(nombres, IDIOMA_EN.get(idioma, idioma), p.get("tema"), letra, p.get("voz"), p.get("acento"), bpm, inst, ", ".join(ex))
        if not g: return base
        fijo = []
        if not inst:
            t0 = tags_base(ids[0], str(ids[0]).lower()); rap = es_rap(ids); fijo.append(voz_caption(ids, p, rap))
            acc = ACENTO_EN.get(p.get("acento") or ""); fijo.append(canta_en(idioma, acc))
        else: fijo.append("instrumental, no vocals")
        if bpm: fijo.append(f"{bpm} BPM")
        gen = tags_base(ids[0], str(ids[0]).lower()).split(",")[0].strip()
        return (pre + ". " if pre else "") + g + ". " + ". ".join(x for x in fijo if x) + f". authentic {gen}" + ("" if gen.lower() in ("pop", "modern pop") else ", NOT generic pop") + ", professional studio production, award-winning quality"
    except Exception: return base
AJUSTES_F = os.path.join(SALIDA, "ajustes-compositor.json"); FUENTES_F = os.path.join(SALIDA, "fuentes-letras.json")
def ajustes_leer():
    try: return {"poeta": True, **json.load(open(AJUSTES_F, encoding="utf8"))}
    except Exception: return {"poeta": True}
def fuentes_guardar(titulo, fu):
    try:
        try: d = json.load(open(FUENTES_F, encoding="utf8"))
        except Exception: d = {}
        d[titulo] = [{"titular": a, "medio": b, "enlace": c} for a, b, c in fu]; json.dump(d, open(FUENTES_F, "w", encoding="utf8"), ensure_ascii=False)
    except Exception: pass
def fuentes_de(titulo):
    try: return json.load(open(FUENTES_F, encoding="utf8")).get(titulo) or []
    except Exception: return []
def descargar_ollama():
    """Saca el modelo de letras de la memoria: en un Mac de 16 GB compite con el motor de música y lo ralentiza."""
    for url in {cl.OLLAMA, "http://127.0.0.1:11434", "http://127.0.0.1:11435"}:
        try:
            tags = json.load(ur.urlopen(url + "/api/ps", timeout=3)).get("models") or []
            for m in tags: ur.urlopen(ur.Request(url + "/api/generate", json.dumps({"model": m.get("name") or m.get("model"), "keep_alive": 0}).encode(), {"Content-Type": "application/json"}), timeout=15).read()
        except Exception: pass
ACE_TMP = os.path.expanduser("~/IslandCrewAI/ACE-Step-1.5/.cache/acestep/tmp/api_audio")
def ocupado():
    nom = {"crear": "una canción", "video": "un videoclip", "yt": "una subida a YouTube", "portada": "una portada", "voz": "un proceso de voz", "mejorar": "una mejora de canción", "sistema": "un reinicio del sistema"}
    return [nom.get(k, k) for k, v in ACTIVO.items() if v]
def _peso(ruta):
    try: return os.path.getsize(ruta)
    except OSError: return 0
def limpiar_temporales(edad_s=1200, todo=False):
    """Borra lo que queda a medias o sobrante: WAVs en bruto del motor de música (carpeta interna del Mac), portadas/vídeos de canciones que ya no están en la biblioteca y temporales. Con todo=True ignora la edad."""
    lib_n = 0; liberado = 0; ahora = time.time(); hay = any(ACTIVO.values())
    lim = ahora + 1 if todo else ahora - (10800 if hay else edad_s)
    def quitar(ruta):
        nonlocal lib_n, liberado
        try:
            if os.path.isdir(ruta): tam = sum(_peso(os.path.join(a, f)) for a, _, fs in os.walk(ruta) for f in fs); shutil.rmtree(ruta, ignore_errors=True)
            else: tam = _peso(ruta); os.remove(ruta)
            liberado += tam; lib_n += 1
        except OSError: pass
    try:
        for f in os.listdir(ACE_TMP):
            q = os.path.join(ACE_TMP, f)
            if not f.startswith("._") and os.path.isfile(q) and os.path.getmtime(q) < lim: quitar(q)
            elif f.startswith("._"): quitar(q)
    except OSError: pass
    if not hay or todo:
        try:
            enlib = {os.path.splitext(x.get("archivo", ""))[0] for x in lib_leer()}
            enlib |= {os.path.splitext(f)[0].replace("-ficha", "") for f in os.listdir(SALIDA) if f.lower().endswith((".mp3", ".wav", ".txt")) and not f.startswith("._")}
            for sub in ("portadas", "videos"):
                b = os.path.join(SALIDA, sub)
                for d in os.listdir(b) if os.path.isdir(b) else []:
                    q = os.path.join(b, d)
                    if d.startswith("._") or (os.path.isdir(q) and d not in enlib and "audiolibro" not in d and os.path.getmtime(q) < (ahora + 1 if todo else ahora - 3600)): quitar(q)
            for pat in ("*_af.wav", "*_rec.wav", "*.part", "*.tmp"):
                for q in glob.glob(os.path.join(SALIDA, pat)): quitar(q)
            yt = os.path.join(SALIDA, "_yt_tmp")
            for f in os.listdir(yt) if os.path.isdir(yt) else []:
                q = os.path.join(yt, f)
                if os.path.getmtime(q) < lim: quitar(q)
        except OSError: pass
    if not hay or todo:   # carpetas temporales que dejan atrás las copias de audio cuando algo se corta a medias
        for pat in ("cb-vg-*", "cb-med-*", "cb-rm-*", "ic-local-*", "cl-*", "mp3-*"):
            for q in glob.glob(os.path.join(tempfile.gettempdir(), pat)):
                try:
                    if os.path.getmtime(q) < (ahora + 1 if todo else ahora - 3600): quitar(q)
                except OSError: pass
    return {"archivos": lib_n, "liberado_mb": round(liberado / 1e6, 1)}

# ═══════════ SISTEMA · diagnóstico y reinicios REALES (cada botón mide el antes y el después) ═══════════
UID = os.getuid(); ACE_LOG = os.path.expanduser("~/IslandCrewAI/acestep.log"); VIGI_LOG = os.path.expanduser("~/IslandCrewAI/puerta-ia/vigilante.log")
def _sh(cmd, t=20):
    """Ejecuta un comando y devuelve su salida; si falla, texto vacío."""
    try: return (subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=t).stdout or "").strip()
    except Exception: return ""
def _say(j, m, **k):
    if j is not None: upd(j, msg=m, **k)
def _pids(pat): return [int(x) for x in _sh(["pgrep", "-f", pat]).split() if x.isdigit() and int(x) != os.getpid()]
def pids_motor():
    """PIDs reales del motor de música: sus procesos y quien escucha en su puerto."""
    s = set(_pids("acestep-api")) | set(_pids("start_api_server_macos")); pt = urlparse(cl.ACE_URL).port or 8001
    s |= {int(x) for x in _sh(f"lsof -nP -iTCP:{pt} -sTCP:LISTEN -t 2>/dev/null").split() if x.isdigit()}
    s.discard(os.getpid()); return sorted(s)
def motor_vivo(): return vivo(cl.ACE_URL + "/health")
def modelo_cargado():
    """¿Tiene el motor sus modelos cargados en memoria (los ~9 GB)? Se cargan al recibir la primera canción."""
    try: return bool((json.load(ur.urlopen(cl.ACE_URL + "/health", timeout=3)).get("data") or {}).get("models_initialized"))
    except Exception: return False

# ── GUARDIÁN DE RECURSOS: lo que evita que el Mac se atasque (el motor carga ~9 GB de golpe; sin disco libre para la memoria de apoyo, macOS congela todo) ──
ULTIMO_MOTOR = {"t": time.time()}   # última vez que el motor tuvo trabajo: el apagado por reposo cuenta desde aquí
def presion_mac():
    """Presión de memoria de macOS: 1 normal, 2 aviso, 4 crítica (con 4 macOS empieza a congelar aplicaciones)."""
    v = _sh(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], 5)
    return int(v) if v.isdigit() else 1
PRESION_TXT = {1: "normal", 2: "alta", 4: "CRÍTICA"}
def swap_mac():
    """(total, usado) de la memoria de apoyo (la que se escribe en el disco), en GB."""
    m = re.search(r"total = ([\d.]+)M\s+used = ([\d.]+)M", _sh(["sysctl", "-n", "vm.swapusage"], 5))
    return (float(m.group(1)) / 1024, float(m.group(2)) / 1024) if m else (0.0, 0.0)
def libre_disco_gb():
    try: return shutil.disk_usage("/").free / 1e9
    except OSError: return 99.0
def termica():
    """Estado térmico REAL que informa macOS (pmset -g therm). limite = % de velocidad que macOS permite a la CPU: 100 es normal; menos = el Mac se está frenando por calor."""
    out = _sh(["pmset", "-g", "therm"], 6); lim = 100
    for m in re.finditer(r"(?:CPU_Speed_Limit|CPU_Scheduler_Limit)\s*=\s*(\d+)", out): lim = min(lim, int(m.group(1)))
    return {"limite": lim, "txt": "normal (macOS no está frenando la CPU)" if lim >= 100 else f"CALIENTE: macOS está frenando la CPU al {lim} %"}
def recursos():
    ml, mt = memoria_mac(); st, su = swap_mac()
    return {"disco": libre_disco_gb(), "presion": presion_mac(), "mem_libre": ml if ml is not None else 99.0, "mem_total": mt or 0.0, "swap_total": st, "swap_usado": su}
_APPS = {"t": 0, "d": []}
def _gb(txt):
    m = re.match(r"\s*([\d.]+)\s*([KMGB]?)", txt)
    return float(m.group(1)) * {"": 1e-9, "B": 1e-9, "K": 1e-6, "M": 1e-3, "G": 1.0}[m.group(2)] if m else 0.0
def _nombre_app(cmd, pid, pm):
    c = cmd.strip()
    if pid in pm: return "Motor de música (ACE-Step)"
    for ini, nom in (("com.apple.WebKit", "Safari y pestañas web"), ("Safari", "Safari y pestañas web"), ("com.apple.Virtua", "Máquina virtual de macOS"), ("Google Chrome", "Google Chrome"), ("Chromium", "Chromium"),
                     ("ollama", "IA de letras (Ollama)"), ("WindowServer", "macOS (sistema)"), ("kernel_task", "macOS (sistema)"), ("Xcode", "Xcode"), ("Android Studio", "Android Studio"), ("WhatsApp", "WhatsApp")):
        if c.startswith(ini): return nom
    return c[:28]
_APPS_ERR = {"t": 0}
def _memoria_procesos():
    """[(pid, GB, nombre)] de lo que más memoria gasta: «top» (la misma cifra que el Monitor de Actividad) y, si no da datos, «ps». Solo mide."""
    try:
        r = subprocess.run(["top", "-l", "1", "-o", "mem", "-n", "45", "-stats", "pid,mem,command"], stdin=subprocess.DEVNULL, capture_output=True, timeout=30); out = []
        for l in r.stdout.decode("utf-8", "replace").splitlines():
            m = re.match(r"\s*(\d+)[*+\-]?\s+([\d.]+[KMGB]?)[+\-]?\s+(.+?)\s*$", l)   # el PID puede llevar «*» (proceso del que top no ve todos los datos)
            if m: out.append((int(m.group(1)), _gb(m.group(2)), m.group(3)))
        if out: return out
        motivo = f"top no devolvió procesos (código {r.returncode}, {len(r.stdout)} bytes, error {r.stderr.decode('utf-8', 'replace')[:120]!r}, final de la salida {r.stdout.decode('utf-8', 'replace')[-260:]!r})"
    except Exception as e: motivo = f"top falló: {e!r}"
    if time.time() - _APPS_ERR["t"] > 600: _APPS_ERR["t"] = time.time(); print(f"{time.strftime('%F %T')} Memoria por aplicación: {motivo}; uso «ps».", flush=True)
    out = []
    for l in _sh(["ps", "-axo", "pid=,rss=,comm="], 20).splitlines():
        m = re.match(r"\s*(\d+)\s+(\d+)\s+(.+?)\s*$", l)
        if m: out.append((int(m.group(1)), int(m.group(2)) / 1e6, os.path.basename(m.group(3))))
    return sorted(out, key=lambda x: -x[1])[:45]
def apps_pesadas(n=6):
    """Lo que más memoria gasta ahora (suma por aplicación), leído de «top»: solo mide, no toca nada."""
    if time.time() - _APPS["t"] < 12 and _APPS["d"]: return _APPS["d"][:n]
    pm = set(pids_motor()); suma = {}
    for pid, gb, cmd in _memoria_procesos():
        nom = _nombre_app(cmd, pid, pm); suma[nom] = suma.get(nom, 0.0) + gb
    d = sorted(({"nombre": k, "gb": round(v, 1)} for k, v in suma.items()), key=lambda x: -x["gb"]); _APPS.update(t=time.time(), d=d); return d[:n]
def disco_necesario(motor_cargado=False, r=None):
    """Disco interno libre que hace falta AHORA para componer: lo que no cabe en la memoria libre se vuelca al disco, más un colchón sobre el corte del guardián; nunca menos de DISCO_MIN_GB. Devuelve (hace_falta, recursos). Con más memoria libre (cerrando Safari o Chrome) hace falta menos disco."""
    r = r or recursos(); falta = 0.0 if motor_cargado else max(0.0, MOTOR_GB - r["mem_libre"])
    return max(DISCO_MIN_GB, falta + MARGEN_DISCO_GB), r
def comprobar_antes(motor_cargado=False):
    """Antes de que el motor cargue sus modelos (~9 GB de golpe): ¿aguanta el Mac? Si no, NO sigue y explica qué cerrar o liberar. Es lo que evita el atasco."""
    if os.environ.get("CB_SIN_GUARDIA"): return
    hace_falta, r = disco_necesario(motor_cargado)
    if r["disco"] >= hace_falta and r["presion"] < 4: return
    apps = ", ".join(f"{a['nombre']} {a['gb']:g} GB" for a in apps_pesadas(4) if not a["nombre"].startswith("Motor"))
    if r["disco"] < hace_falta: txt = f"No enciendo el motor porque tu Mac se atascaría: al disco interno le quedan {r['disco']:.1f} GB libres y para componer ahora necesita {hace_falta:.1f} GB (el motor usa unos {MOTOR_GB:g} GB de memoria y lo que no cabe en la memoria libre se vuelca al disco)."
    else: txt = "No enciendo el motor porque tu Mac ya está sin memoria (presión crítica)."
    raise RuntimeError(txt + (f" Ahora gastan más memoria: {apps}." if apps else "") + " Cierra Safari y Chrome (Sistema → «Cerrar navegadores»), libera disco (Sistema → «Qué ocupa el disco») y vuelve a pulsar Crear.")
class Guardian:
    """Vigila disco y memoria MIENTRAS el motor compone. Si el Mac está a punto de atascarse, MATA el motor (libera ~9 GB al instante) y cancela el trabajo. Es lo que habría evitado el bloqueo."""
    def __init__(self, j=None): self.j = j; self.parar = threading.Event(); self.motivo = ""
    def __enter__(self): threading.Thread(target=self._vigilar, daemon=True).start(); return self
    def __exit__(self, *a): self.parar.set(); return False
    def _vigilar(self):
        crit = 0; cal = 0; n = 0
        while not self.parar.wait(2.0):
            try:
                n += 1; d = libre_disco_gb(); crit = crit + 1 if presion_mac() >= 4 else 0
                if d < DISCO_CORTE_GB: return self._cortar(f"al disco interno le quedaban {d:.1f} GB libres")
                if crit >= 10: return self._cortar("el Mac llevaba 20 segundos sin memoria")
                if n % 3 == 0:   # cada 6 s: ¿macOS está frenando la CPU por calor?
                    lim = termica()["limite"]; cal = cal + 1 if lim < TERMICA_CORTE else 0
                    if cal >= 3: return self._cortar(f"macOS estaba frenando la CPU al {lim} % por calor", "Deja que el Mac se enfríe unos minutos (con la ventilación libre y sin otras aplicaciones pesadas) y vuelve a crear.")
            except Exception: pass
    def _cortar(self, porque, consejo="Cierra Safari y Chrome, libera disco (Sistema → «Qué ocupa el disco») y vuelve a crear."):
        self.motivo = f"Paré el motor para que el Mac no se {'recalentara' if 'calor' in porque else 'atascara'}: {porque}. {consejo}"
        fm.CANCELAR.set(); _sh(["pkill", "-9", "-f", "acestep-api"], 10); _sh(["pkill", "-9", "-f", "start_api_server_macos"], 10); self.parar.set()
        print("GUARDIÁN: " + self.motivo, flush=True)
def vigilar_motor_una_vez():
    """Una pasada del apagado por reposo. Devuelve True si apagó el motor."""
    if os.environ.get("CB_MOTOR_SIEMPRE") or any(ACTIVO.get(k) for k in ("crear", "mejorar", "sistema")): return False
    if not pids_motor(): return False
    ocioso = time.time() - ULTIMO_MOTOR["t"]; st = fm.estadisticas_motor()
    if st and (st.get("running") or st.get("queued")) and ocioso < 900: return False   # está trabajando para otro (p. ej. la cola de la web)
    r = recursos()
    if ocioso >= REPOSO_S or (ocioso >= 30 and (r["presion"] >= 2 or r["disco"] < DISCO_MIN_GB)):
        antes, ok = parar_motor(); print(f"Motor apagado tras {int(ocioso)} s sin trabajo (presión {r['presion']}, disco {r['disco']:.1f} GB): procesos {antes} → {'parado' if ok else 'SIGUE VIVO'}.", flush=True); _EST["t"] = 0; return ok
    return False
def vigilar_motor():
    """Cada 15 s: si el motor lleva REPOSO_S sin trabajar lo apaga (libera ~9 GB; se enciende solo al crear). Con el Mac justo de memoria o disco lo apaga antes. CB_MOTOR_SIEMPRE=1 lo desactiva."""
    while True:
        time.sleep(15)
        try: vigilar_motor_una_vez()
        except Exception as e: print("vigilar_motor:", e, flush=True)
def cerrar_navegadores(j=None):
    """Cierra Safari y Chrome «con educación» (como Cmd+Q: recuperan las pestañas al abrirlos) y mide la memoria de antes y de después. Chrome solo si no es la ventana de este programa."""
    antes = recursos(); cerrados = []; sigue = []
    for app in ("Safari", "Google Chrome", "Chromium"):
        if app != "Safari" and not os.environ.get("CB_NO_VENTANA"): continue   # sin ventana propia, este programa vive dentro de Chrome
        if not _sh(["pgrep", "-x", app]): continue
        _say(j, f"Cerrando {app}…"); _sh(["osascript", "-e", f'tell application "{app}" to quit'], 20); t0 = time.time()
        while time.time() - t0 < 12 and _sh(["pgrep", "-x", app]): time.sleep(0.5)
        (sigue if _sh(["pgrep", "-x", app]) else cerrados).append(app)
    time.sleep(2); _APPS["t"] = 0; return {"cerrados": cerrados, "siguen": sigue, "antes": antes, "despues": recursos()}
def parar_motor(rapido=False):
    """Cierra el motor de música DE VERDAD: con calma (SIGTERM) y, si no obedece, a la fuerza (SIGKILL); rapido=True va directo a SIGKILL. Devuelve (procesos que había, ya no queda ninguno)."""
    antes = pids_motor()
    for sig, espera in (((9, 8),) if rapido else ((15, 15), (9, 6))):
        for pid in pids_motor():
            try: os.kill(pid, sig)
            except OSError: pass
        t0 = time.time()
        while time.time() - t0 < espera:
            if not pids_motor(): return antes, True
            time.sleep(0.5)
    return antes, not pids_motor()
def liberar_motor_para_mezclar(j=None):
    """La mezcla de la voz (Demucs + ffmpeg) no usa el motor de música pero sí mucha memoria: si nadie más lo está usando, se apaga ya y deja libres sus ~9 GB.
    Nunca rompe la canción: si algo no cuadra (otro trabajo lo usa, no se deja cerrar…) lo deja como estaba y sigue. Devuelve True si lo apagó."""
    try:
        if any(ACTIVO.get(k) for k in ("mejorar", "sistema")) or not pids_motor(): return False
        st = fm.estadisticas_motor()
        if st and (st.get("running") or st.get("queued")): return False   # está trabajando para otro (p. ej. la cola de la web): no se toca
        _say(j, "Apago el motor de música para dejar memoria libre a la mezcla de la voz…")
        antes, ok = parar_motor(); _EST["t"] = 0
        print(f"{time.strftime('%F %T')} Motor apagado antes de mezclar la voz: procesos {antes} → {'parado' if ok else 'SIGUE VIVO'}.", flush=True)
        return ok
    except Exception as e:
        print("liberar_motor_para_mezclar:", e, flush=True); return False
def reiniciar_motor(j=None):
    """Reinicio REAL del motor: lo cierra, comprueba que no queda ni un proceso, lo enciende y comprueba que responde. Devuelve el informe."""
    t0 = time.time(); _say(j, "Cerrando el motor de música…")
    antes, cerrado = parar_motor()
    if not cerrado: raise RuntimeError("No consigo cerrar el motor de música (siguen en marcha los procesos " + ", ".join(map(str, pids_motor())) + "). Reinicia el Mac.")
    time.sleep(2); limpiar_temporales(60)
    _say(j, "Encendiendo el motor otra vez (tarda 1-2 minutos)…")
    try: cl.asegurar_acestep()
    except SystemExit as e: raise RuntimeError(msg_error(e))
    _EST["t"] = 0; return {"antes": antes, "despues": pids_motor(), "responde": motor_vivo(), "tardo_s": int(time.time() - t0), "tareas": fm.estadisticas_motor()}
def preparar_motor(j=None):
    """Antes de mandar una canción: que el motor responda y no tenga una tarea vieja atascada ocupándolo (bloquearía la cola para siempre)."""
    t0 = time.time(); comprobar_antes(motor_cargado=modelo_cargado())   # el Mac aguanta? (si no, se para aquí y explica qué hacer)
    if not motor_vivo():
        _say(j, "Encendiendo el motor de música…")
        try: cl.asegurar_acestep()
        except SystemExit as e: raise RuntimeError(msg_error(e))
    while True:
        st = fm.estadisticas_motor()
        if not st or not (st.get("running") or st.get("queued")): return
        if time.time() - ULTIMO_MOTOR["t"] > 600 or time.time() - t0 > 900: break   # lleva >10 min «trabajando» sin que este programa le haya pedido nada: tarea huérfana
        _say(j, "El motor está terminando otra tarea; espero a que acabe…"); time.sleep(10)
    _say(j, "El motor tenía una tarea vieja atascada: lo reinicio para que no bloquee tu canción…"); reiniciar_motor(j)
def generar_seguro(pet, etiqueta, j=None):
    """fm.generar con red de seguridad: si el motor se cuelga, se cae, se queda sin memoria o devuelve un error, lo REINICIA de verdad y repite una vez
    (sin el modo «pensar» si estaba activo). Los errores de disco y la cancelación suben tal cual. Devuelve True/False."""
    preparar_motor(j)
    try:
        for intento in (1, 2):
            motivo = ""
            with Guardian(j) as g:   # vigila disco y memoria mientras compone: si el Mac se va a atascar, mata el motor y cancela (no se reintenta)
                try:
                    if fm.generar(dict(pet), etiqueta): return True      # dict(): generar() le quita «meta» a lo que recibe
                    motivo = "el motor devolvió un error"
                except fm.Cancelado:
                    if g.motivo: raise RuntimeError(g.motivo)
                    raise
                except fm.MotorColgado as e:
                    if g.motivo: raise RuntimeError(g.motivo)
                    if fm.CANCELAR.is_set(): raise fm.Cancelado("Cancelado: lo paraste desde Sistema.")
                    motivo = msg_error(e)
                except SystemExit:
                    if g.motivo: raise RuntimeError(g.motivo)
                    raise
                except (OSError, ValueError, KeyError, IndexError) as e:
                    if g.motivo: raise RuntimeError(g.motivo)
                    motivo = "el motor no contestó (" + str(e)[:80] + ")"
            if g.motivo: raise RuntimeError(g.motivo)
            if intento == 2 or fm.CANCELAR.is_set(): return False
            _say(j, f"Fallo del motor: {motivo}. Lo reinicio y lo intento otra vez…")
            if MODO_MOTOR["ligero"] and cl.ACE_CMD is ACE_CMD_LIGERO and not os.environ.get("CB_MOTOR_SOLO_LIGERO"): cl.ACE_CMD = ACE_CMD_COMPLETO; MODO_MOTOR["ligero"] = False; _say(j, "El motor ligero falló: pruebo con el motor completo…")   # red de seguridad si el modo ligero no funcionara en este Mac
            reiniciar_motor(j); comprobar_antes(); pet["seed"] = random.randint(1, 2**31 - 1)
            if pet.get("thinking"): pet["thinking"] = False
        return False
    finally: ULTIMO_MOTOR["t"] = time.time()
def reiniciar_ia(j=None):
    """Reinicio REAL de la IA de letras (Puerta IA / Ollama): comprueba el proceso de antes, el de después y que responde."""
    t0 = time.time(); antes = _pids("ollama serve"); _say(j, "Reiniciando la IA de letras…")
    if "es.islandcrew.puerta-ia" in _launchd(): _sh(["launchctl", "kickstart", "-k", f"gui/{UID}/es.islandcrew.puerta-ia"], 30)
    else:
        for pid in antes:
            try: os.kill(pid, 15)
            except OSError: pass
        time.sleep(2)
        try: cl.modelo_ollama()
        except BaseException: pass
    for _ in range(40):
        if vivo("http://127.0.0.1:11434/api/tags") or vivo("http://127.0.0.1:11435/api/tags"): break
        time.sleep(1.5)
    _EST["t"] = 0; return {"antes": antes, "despues": _pids("ollama serve"), "responde": vivo("http://127.0.0.1:11434/api/tags") or vivo("http://127.0.0.1:11435/api/tags"), "tardo_s": int(time.time() - t0)}
def cancelar_trabajos(j=None):
    """Para de verdad los trabajos atascados: avisa a los hilos, reinicia el motor si estaba componiendo (no tiene botón de parar) y deja la cola libre."""
    act = {k: v for k, v in ACTIVO.items() if v and k != "sistema"}; inf = {"cancelados": list(act), "motor_reiniciado": False}
    fm.CANCELAR.set()
    try:
        for k, jid in act.items():
            jb = JOBS.get(jid)
            if jb and jb.get("ok") is None: upd(jb, fase="fallo", ok=False, msg="Cancelado desde Sistema.")
        if "crear" in act or "mejorar" in act: inf["motor"] = reiniciar_motor(j); inf["motor_reiniciado"] = True
        t0 = time.time()
        while any(ACTIVO.get(k) for k in act) and time.time() - t0 < 25: time.sleep(0.5)
        for k in act:
            if ACTIVO.get(k): ACTIVO[k] = None; inf.setdefault("liberados_a_la_fuerza", []).append(k)
    finally: fm.CANCELAR.clear()
    inf["restos"] = limpiar_temporales(60); return inf
def liberar_espacio(j=None):
    """Borra lo sobrante de verdad y mide cuánto espacio libre había antes y después."""
    antes = shutil.disk_usage("/").free / 1e9; _say(j, "Borrando restos temporales y soltando la IA de la memoria…")
    r = limpiar_temporales(300); descargar_ollama(); time.sleep(1); _EST["t"] = 0
    return {"antes_gb": round(antes, 2), "despues_gb": round(shutil.disk_usage("/").free / 1e9, 2), "restos": r["archivos"], "liberado_mb": r["liberado_mb"]}
CARPETAS_PESADAS = ["~/Library/Caches", "~/Library/Developer", "~/Library/Application Support", "~/Library/Logs", "~/.gradle", "~/.android", "~/.npm", "~/.cache", "~/.ollama", "~/Downloads", "~/AndroidStudioProjects", "~/IslandCrewAI"]
def espacio_ocupado(j=None):
    """Qué carpetas del disco interno ocupan más (solo mide; no borra nada). Va en el orden de más a menos."""
    out = []
    for i, c in enumerate(CARPETAS_PESADAS):
        ruta = os.path.expanduser(c)
        if not os.path.isdir(ruta): continue
        _say(j, f"Midiendo {c}…", pc=5 + int(90 * i / len(CARPETAS_PESADAS)))
        kb = _sh(["du", "-sk", "-x", ruta], 90).split("\t")[0].split(" ")[0]
        if kb.isdigit(): out.append({"carpeta": c, "gb": round(int(kb) / 1e6, 2)})
    return sorted(out, key=lambda x: -x["gb"])
def puerto_actual():
    """Puerto en el que está escuchando ESTE proceso (0 si no se sabe)."""
    try:
        i = json.load(open(INFO))
        return int(i["port"]) if int(i["pid"]) == os.getpid() else 0
    except Exception: return 0
def reiniciar_app():
    """Reinicia este programa de verdad: lanza una copia nueva (otro número de proceso y otra clave de sesión) y se cierra. Vuelve a salir en el MISMO puerto: la ventana abierta se reconecta sola."""
    log = os.path.expanduser("~/IslandCrewAI/cabra-beats-app.log")
    cmd = "sleep 1.5; exec " + " ".join(shlex.quote(a) for a in (sys.executable, os.path.abspath(__file__))) + " >> " + shlex.quote(log) + " 2>&1"
    pt = puerto_actual(); env = {**os.environ, "CB_NO_VENTANA": "1"}
    if pt: env["CB_PUERTO"] = str(pt)
    subprocess.Popen(["/bin/bash", "-c", cmd], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
    threading.Thread(target=lambda: (time.sleep(0.6), os._exit(0)), daemon=True).start()
VIGI_DIR = os.path.expanduser("~/IslandCrewAI/puerta-ia"); VIGI_PLIST = os.path.expanduser("~/Library/LaunchAgents/es.islandcrew.vigilante.plist")
VIGI_PLIST_TXT = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>es.islandcrew.vigilante</string>
<key>ProgramArguments</key><array><string>{python}</string><string>{script}</string></array>
<key>EnvironmentVariables</key><dict><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
<key>StartInterval</key><integer>120</integer><key>RunAtLoad</key><true/>
<key>StandardOutPath</key><string>/dev/null</string>
<key>StandardErrorPath</key><string>{err}</string>
</dict></plist>
"""
PYTHONS_SISTEMA = ("/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3", "/usr/bin/python3")
_PY_VIGI = {}
def python_estable():
    """El Python con el que launchd ejecuta el vigilante: uno instalado en el sistema (no el entorno de ACE-Step, que puede cambiar o desaparecer)."""
    if "py" not in _PY_VIGI:
        _PY_VIGI["py"] = next((c for c in PYTHONS_SISTEMA if os.path.isfile(c) and os.access(c, os.X_OK) and _sh([c, "-c", "import sys; print(sys.version_info >= (3, 8))"], 15) == "True"), sys.executable)
    return _PY_VIGI["py"]
def _plist_vigilante(): return VIGI_PLIST_TXT.format(python=python_estable(), script=os.path.join(VIGI_DIR, "vigilante.py"), err=os.path.join(VIGI_DIR, "vigilante.err")).encode("utf-8")
def _leer(ruta):
    try:
        with open(ruta, "rb") as f: return f.read()
    except OSError: return None
def vigilante_al_dia():
    """True si el vigilante instalado es igual al de este programa, su trabajo de launchd lo lanza con Python y ya no queda el antiguo de bash (o aquí no hay copia con la que comparar)."""
    orig = _leer(os.path.join(AQUI, "puerta-ia", "vigilante.py"))
    if orig is None: return True
    return _leer(os.path.join(VIGI_DIR, "vigilante.py")) == orig and _leer(VIGI_PLIST) == _plist_vigilante() and not os.path.exists(os.path.join(VIGI_DIR, "vigilante.sh"))
def vigilante_ultima():
    """Segundos desde la última vez que el vigilante se ejecutó SOLO (lo anota él mismo en cada pasada); None si nunca."""
    try: return time.time() - os.path.getmtime(os.path.join(VIGI_DIR, ".vigilante", "ultima"))
    except OSError: return None
def asegurar_vigilante():
    """Deja el vigilante instalado y al día SIN que nadie lo haga a mano: copia vigilante.py a ~/IslandCrewAI/puerta-ia/ (un trabajo de launchd no puede leer Descargas ni Escritorio),
    escribe su trabajo de launchd (Python, cada 2 minutos) y lo carga; si estaba cargado el antiguo de bash, lo sustituye y aparta el script viejo. Devuelve lo que ha hecho ('' si ya estaba todo bien)."""
    hecho = []; orig = os.path.join(AQUI, "puerta-ia", "vigilante.py"); dest = os.path.join(VIGI_DIR, "vigilante.py"); nuevo = _leer(orig); job = "es.islandcrew.vigilante"
    if nuevo is not None and _leer(dest) != nuevo:
        os.makedirs(VIGI_DIR, exist_ok=True)
        tmp = dest + ".nuevo"
        with open(tmp, "wb") as f: f.write(nuevo)
        os.chmod(tmp, 0o755); os.replace(tmp, dest)   # reemplazo atómico: si justo se está ejecutando, acaba con la copia vieja sin romperse
        hecho.append("actualizado a la versión de este programa")
    if os.path.isfile(dest):
        plist = _plist_vigilante(); cambio = _leer(VIGI_PLIST) != plist; cargado = job in _launchd()
        if cambio or not cargado:
            if cambio:
                os.makedirs(os.path.dirname(VIGI_PLIST), exist_ok=True); tmp = VIGI_PLIST + ".nuevo"
                with open(tmp, "wb") as f: f.write(plist)
                os.replace(tmp, VIGI_PLIST)
            if cargado: _sh(["launchctl", "bootout", f"gui/{UID}/{job}"], 20); time.sleep(1)   # sustituye el trabajo viejo (bash) por el de Python
            for _ in range(5):
                _sh(["launchctl", "bootstrap", f"gui/{UID}", VIGI_PLIST], 20)
                if job in _launchd(): break
                time.sleep(1)
            hecho.append(("pasado a Python y " if cambio and cargado else "") + ("cargado en launchd (se ejecuta cada 2 minutos)" if job in _launchd() else "NO he podido cargarlo en launchd"))
        viejo = os.path.join(VIGI_DIR, "vigilante.sh")
        if os.path.exists(viejo) and job in _launchd():   # el de bash ya no lo usa nadie: se aparta (no se borra)
            os.makedirs(os.path.join(VIGI_DIR, "_antiguo"), exist_ok=True)
            for f in (viejo, viejo + ".antes"):
                if os.path.exists(f): os.replace(f, os.path.join(VIGI_DIR, "_antiguo", os.path.basename(f)))
            hecho.append("el vigilante antiguo (bash) se ha guardado en _antiguo")
    return " y ".join(hecho)
def _vigilante_al_arrancar():
    time.sleep(3)
    try:
        r = asegurar_vigilante()
        if r: print(f"{time.strftime('%F %T')} Vigilante: {r}.", flush=True)
    except BaseException as e: print(f"{time.strftime('%F %T')} Vigilante: no he podido comprobarlo ({e}).", flush=True)
def ejecutar_vigilante():
    """Pasa el vigilante ahora mismo (el mismo que corre solo cada 2 minutos) y devuelve lo que ha comprobado."""
    for c in (os.path.join(VIGI_DIR, "vigilante.py"), os.path.join(AQUI, "puerta-ia", "vigilante.py")):
        if os.path.isfile(c): return [l for l in _sh([python_estable(), c], 120).splitlines() if l.strip()][-14:]
    return ["El vigilante no está instalado: el botón «Instalar / reparar» lo instala."]
def _launchd():
    """{etiqueta: PID o None} de los trabajos es.islandcrew.* que launchd tiene cargados."""
    out = {}
    for l in _sh(["launchctl", "list"]).splitlines():
        c = l.split("\t")
        if len(c) == 3 and c[2].startswith("es.islandcrew."): out[c[2]] = int(c[0]) if c[0].isdigit() else None
    return out
def reiniciar_launchd(label, j=None):
    ld = _launchd()
    if label not in ld: raise RuntimeError(f"«{label}» no está instalado en este Mac.")
    _say(j, f"Reiniciando {label}…"); _sh(["launchctl", "kickstart", "-k", f"gui/{UID}/{label}"], 30); time.sleep(4)
    return {"antes": ld.get(label), "despues": _launchd().get(label)}
def _dur_txt(s):
    s = int(max(0, s)); d, r = divmod(s, 86400); h, r = divmod(r, 3600); m = r // 60
    return (f"{d} d " if d else "") + (f"{h} h " if (h or d) else "") + f"{m} min"
def memoria_mac():
    """(libre, total) en GB: libre = páginas libres + inactivas + especulativas."""
    try:
        tot = int(_sh(["sysctl", "-n", "hw.memsize"])) / 1e9; vm = _sh(["vm_stat"]); pag = int(re.search(r"page size of (\d+) bytes", vm).group(1))
        n = lambda k: int(re.search(k + r":\s+(\d+)", vm).group(1))
        return round((n("Pages free") + n("Pages inactive") + n("Pages speculative")) * pag / 1e9, 1), round(tot, 1)
    except Exception: return None, None
def url_web_configurada():
    """Lee SOLO la línea ISLANDCREW_URL de ~/.islandcrew-env (nunca las claves)."""
    try:
        for l in open(os.path.expanduser("~/.islandcrew-env"), encoding="utf8", errors="ignore"):
            m = re.match(r"\s*(?:export\s+)?ISLANDCREW_URL\s*=\s*['\"]?([^'\"\s#]+)", l)
            if m: return m.group(1)
    except OSError: pass
    return ""
_SIS = {"t": 0, "d": None}
def estado_sistema():
    """Foto REAL del sistema para el panel «Sistema»: cada parte con sus números de verdad y los problemas que se ven."""
    if time.time() - _SIS["t"] < 3 and _SIS["d"]: return _SIS["d"]
    ahora = time.time(); gb_int = shutil.disk_usage("/").free / 1e9; mem_l, mem_t = memoria_mac(); ld = _launchd(); pm = pids_motor(); mv = bool(pm) and motor_vivo(); rc = recursos(); apps = apps_pesadas(6); th = termica()
    salud = {}
    if mv:
        try: salud = json.load(ur.urlopen(cl.ACE_URL + "/health", timeout=3)).get("data") or {}
        except Exception: salud = {}
    st = fm.estadisticas_motor() if mv else None; rss_gb = 0.0; et = "?"
    if pm:
        py = next((x for x in pm if "python" in _sh(["ps", "-o", "comm=", "-p", str(x)]).lower()), pm[-1]); rss = _sh(["ps", "-o", "rss=", "-p", str(py)]).strip(); et = _sh(["ps", "-o", "etime=", "-p", str(py)]).strip() or "?"
        rss_gb = int(rss) / 1e6 if rss.isdigit() else 0.0
    ia_ok = vivo("http://127.0.0.1:11434/api/tags") or vivo("http://127.0.0.1:11435/api/tags"); cargados = []
    if ia_ok:
        try: cargados = [m.get("name") for m in (json.load(ur.urlopen("http://127.0.0.1:11434/api/ps", timeout=3)).get("models") or [])]
        except Exception: cargados = []
    url_web = url_web_configurada(); web_ok = bool(url_web) and vivo(url_web)
    try: gb_t5 = shutil.disk_usage("/".join(SALIDA.split("/")[:3]) if SALIDA.startswith("/Volumes/") else SALIDA).free / 1e9 if t5_ok() else None
    except Exception: gb_t5 = None
    lib = lib_leer(); ult = max((x.get("creada") or "" for x in lib), default="")
    vig_carg = "es.islandcrew.vigilante" in ld; vig_dia = vigilante_al_dia(); vig_ok = vig_carg and vig_dia; vig_ult = vigilante_ultima()
    vig_txt = ("hace " + (_dur_txt(vig_ult) if vig_ult >= 60 else "menos de 1 min")) if vig_ult is not None else "nunca todavía"
    try: gu = gvoz().resumen_uso(); gu_txt = gvoz().texto_uso(gu, sep=" · "); gu_ok = ((gu["libres"] > 0) and not (gu["por_clave"] and all(x["mala"] for x in gu["por_clave"]))) if gu["clave"] else None
    except Exception as e: gu = None; gu_txt = "no puedo leer el medidor: " + str(e)[:80]; gu_ok = None
    try: ah = ma.estado() if ma else None
    except Exception: ah = None
    ah_ok = None; ah_txt = ""
    if ah and ah.get("existe"):
        if ah.get("desactivado"): ah_ok = None; ah_txt = "desactivado (CB_SIN_AHORRO=1): el motor usa el doble de memoria"
        elif ah["aplicado"]: ah_ok = True; ah_txt = "puesto: el motor gasta unos 10 GB en vez de 12 al componer (decoder en bf16 sin perder calidad, sin copias repetidas, piezas de PyTorch en bf16 y el audio se decodifica en ventanas pequeñas). Se estrena al encender el motor"
        else: ah_ok = False; ah_txt = "NO está puesto (el motor no es el esperado): se compone igual pero con el doble de memoria. Mira «Reiniciar programa» y el registro" if not ah.get("parcheable") else "pendiente: se pone solo al encender el motor"
    motor_en_ram = bool(salud.get("models_initialized")); disco_hace_falta, _ = disco_necesario(motor_en_ram, rc)   # la misma cuenta que hace el guardián antes de encender el motor: así el panel y el botón Crear no se contradicen
    comp = [
        {"id": "app", "nombre": "Programa Cabra Beats", "ok": True, "detalle": f"en marcha desde hace {_dur_txt(ahora - T_INICIO)} · proceso {os.getpid()}", "accion": "app", "boton": "Reiniciar programa"},
        {"id": "motor", "nombre": "Motor de música (ACE-Step)", "ok": (True if mv else (False if pm else None)),
         "detalle": (f"responde · procesos {', '.join(map(str, pm))} · memoria {rss_gb:.1f} GB · encendido hace {et} · tareas en curso {(st or {}).get('running', 0)}, en cola {(st or {}).get('queued', 0)} · modelo {'cargado' if salud.get('models_initialized') else 'sin cargar (se carga al crear)'}" if mv else ("tiene procesos pero NO responde: está colgado" if pm else "apagado: se enciende solo al crear una canción")) + (f" · se apaga solo tras {int(REPOSO_S // 60)} min sin trabajo" if mv else "") + (" · modo ligero (sin modelo de lenguaje)" if (pm and MODO_MOTOR["ligero"]) else ""), "accion": "motor", "boton": "Reiniciar motor", "accion2": "apagar", "boton2": "Apagar motor"},
        {"id": "ia", "nombre": "IA de letras (Puerta IA / Ollama)", "ok": True if ia_ok else None, "detalle": ("responde" + (" · en memoria: " + ", ".join(cargados) if cargados else " · sin modelo en memoria (se carga al escribir)")) if ia_ok else "apagada: se enciende sola al escribir una letra", "accion": "ia", "boton": "Reiniciar IA"},
        {"id": "gemini", "nombre": "Voz de Gemini · medidor de peticiones (cuota gratuita diaria)", "ok": gu_ok, "detalle": gu_txt, "accion": "", "boton": ""},
        *([{"id": "ahorro", "nombre": "Ahorro de memoria del motor de música", "ok": ah_ok, "detalle": ah_txt, "accion": "", "boton": ""}] if ah_txt else []),
        {"id": "disco", "nombre": "Disco interno del Mac", "ok": gb_int >= disco_hace_falta, "detalle": f"{gb_int:.1f} GB libres · ahora hacen falta {disco_hace_falta:.1f} GB para componer" + (" (con el motor ya encendido)" if motor_en_ram else f" (el motor usa unos {MOTOR_GB:g} GB de memoria y lo que no cabe en la memoria libre se escribe en el disco; nunca menos de {DISCO_MIN_GB:g} GB)"), "accion": "liberar", "boton": "Liberar espacio"},
        {"id": "t5", "nombre": "Disco T5 EVO (donde se guarda la música)", "ok": t5_ok(), "detalle": (f"conectado · {gb_t5:.0f} GB libres · {len(lib)} canciones" if gb_t5 is not None else "NO está conectado"), "accion": "", "boton": ""},
        {"id": "memoria", "nombre": "Memoria y temperatura del Mac", "ok": (rc["presion"] < 4 and th["limite"] >= TERMICA_CORTE and (mem_l is None or mem_l >= 1.5)),
         "detalle": ((f"{mem_l} GB libres de {mem_t} GB · presión {PRESION_TXT.get(rc['presion'], '?')} · memoria de apoyo escrita en el disco: {rc['swap_usado']:.1f} GB · gastan más: " + ", ".join(f"{a['nombre']} {a['gb']:g} GB" for a in apps[:4])) if mem_l is not None else "memoria: no disponible") + f" · temperatura: {th['txt']}", "accion": "navegadores", "boton": "Cerrar navegadores"},
        {"id": "vigilante", "nombre": "Vigilante (repara solo cada 2 minutos)", "ok": vig_ok,
         "detalle": (f"instalado y al día (programa en Python) · última comprobación {vig_txt} · se ejecuta cada 2 minutos aunque este programa esté cerrado: si la app se cae la reabre, y si el Mac se queda sin memoria apaga el motor" if vig_ok else ("instalado, pero es una versión antigua o todavía de bash: el botón lo actualiza" if vig_carg else "NO instalado: nadie repara nada cuando no estás. El botón lo instala")), "accion": "vigilante", "boton": "Instalar / reparar y comprobar ahora"},
        {"id": "fabrica", "nombre": "Trabajador de la cola web (Oficina)", "ok": ("es.islandcrew.fabrica" in ld and web_ok) if "es.islandcrew.fabrica" in ld else None,
         "detalle": (f"apunta a {url_web}: " + ("responde" if web_ok else "ahí no hay nada, la cola de la web no puede trabajar") if url_web else "sin dirección de la web configurada") if "es.islandcrew.fabrica" in ld else "no instalado (no hace falta para Cabra Beats Personal)", "accion": "fabrica" if "es.islandcrew.fabrica" in ld else "", "boton": "Reiniciar trabajador"}]
    pr = []
    def prob(nivel, txt, arreglo=""): pr.append({"nivel": nivel, "txt": txt, "arreglo": arreglo})
    if gb_int < disco_hace_falta:
        prob("ko", f"Al Mac solo le quedan {gb_int:.1f} GB libres en el disco interno y ahora hacen falta {disco_hace_falta:.1f} GB para componer: el programa no enciende el motor para que el Mac no se cuelgue (al componer escribe 1-2,5 GB de memoria de apoyo en el disco y, si le quedan menos de {DISCO_CORTE_GB:g} GB, el guardián apaga el motor). Cierra Safari y Chrome (con más memoria libre hace falta menos disco) o pulsa «Qué ocupa el disco» y libera lo que no uses.", "espacio")
    if rc["presion"] >= 4: prob("ko", "El Mac está sin memoria (presión crítica): las aplicaciones se congelan y se calienta. Cierra Safari y Chrome (botón «Cerrar navegadores») y apaga el motor si no estás componiendo.", "navegadores")
    elif rc["swap_usado"] >= 4: prob("aviso", f"El Mac está usando {rc['swap_usado']:.1f} GB del disco como memoria de apoyo: va lento y calienta. Cierra Safari y Chrome o reinicia el Mac.", "navegadores")
    if th["limite"] < TERMICA_CORTE: prob("ko", f"El Mac está caliente: macOS está frenando la CPU al {th['limite']} %. Apaga el motor de música y deja que se enfríe unos minutos con la ventilación libre.", "apagar")
    if not t5_ok(): prob("ko", "No está conectado el disco T5 EVO: sin él no se puede guardar la música.")
    if pm and not mv: prob("ko", "El motor de música tiene procesos pero no responde (colgado).", "motor")
    try: quieto = ahora - os.path.getmtime(ACE_LOG)
    except OSError: quieto = 0
    if mv and st and (st.get("running") or st.get("queued")) and not (ACTIVO["crear"] or ACTIVO["mejorar"]) and quieto > 300: prob("ko", "El motor tiene una tarea atascada de antes que bloquea las nuevas canciones.", "motor")
    for k, jid in ACTIVO.items():
        jb = JOBS.get(jid) if jid else None
        if jb and k != "voz" and ahora - jb.get("t", ahora) > 600: prob("ko", f"El trabajo «{k}» lleva {_dur_txt(ahora - jb['t'])} sin avanzar.", "cola")
    if gu and gu["clave"] and gu["por_clave"] and all(x["mala"] for x in gu["por_clave"]): prob("aviso", "Google no acepta " + ("la clave" if gu["claves"] == 1 else "ninguna de las claves") + " de Gemini (mal copiada o revocada). Revisa GEMINI_API_KEY en el archivo .env; mientras, las canciones con «Voz de Gemini» salen con la voz del propio motor.")
    elif gu and gu["clave"] and gu["libres"] == 0:
        _en = f" en tus {gu['claves']} claves" if gu["claves"] > 1 else ""
        prob("aviso", f"La cuota gratuita DIARIA de la voz de Gemini está agotada{_en} (peticiones contadas hoy: {gu['total']}). Vuelve hacia las {gvoz()._hora_local(gu['vuelve'])} (hora de este Mac). Hasta entonces las canciones con «Voz de Gemini» salen con la voz del propio motor de música (te lo aviso en cada una).")
    if not ia_ok: prob("aviso", "La IA local de letras está apagada (se enciende sola al escribir; si falla, pulsa «Reiniciar IA»).", "ia")
    if not vig_carg: prob("aviso", "El vigilante no está instalado: si el programa o el motor se cuelgan cuando no estás, nadie los repara.", "vigilante")
    elif not vig_dia: prob("aviso", "El vigilante instalado es una versión antigua (o todavía de bash): no sabe reabrir Cabra Beats si se cae ni apagar el motor si el Mac se queda sin memoria.", "vigilante")
    elif vig_ult is None or vig_ult > 900: prob("aviso", f"El vigilante está instalado pero su última comprobación fue {vig_txt} (debería ser cada 2 minutos; si el Mac estaba dormido es normal). Pulsa «Instalar / reparar y comprobar ahora».", "vigilante")
    if "es.islandcrew.fabrica" in ld and url_web and not web_ok: prob("aviso", f"El trabajador de la cola web apunta a {url_web}, donde no hay nada: la cola de la web no puede trabajar. Cabra Beats Personal no depende de eso.")
    try: dias = (datetime.datetime.now() - datetime.datetime.strptime(ult[:16], "%Y-%m-%d %H:%M")).days if ult else None
    except ValueError: dias = None
    if dias is not None and dias >= 3: prob("aviso", f"Hace {dias} días que no se crea ninguna canción (la última: {ult}).")
    trab = [{"tipo": k, "id": jid, "msg": (JOBS.get(jid) or {}).get("msg", ""), "desde_s": int(ahora - (JOBS.get(jid) or {}).get("t0", ahora)), "sin_avanzar_s": int(ahora - (JOBS.get(jid) or {}).get("t", ahora))} for k, jid in ACTIVO.items() if jid]
    _SIS.update(t=time.time(), d={"pid": os.getpid(), "inicio": int(T_INICIO), "componentes": comp, "problemas": pr, "trabajos": trab, "recursos": rc, "termica": th, "apps": apps, "vigilante_log": _sh(["tail", "-n", "5", VIGI_LOG]).splitlines()}); return _SIS["d"]
def informe_motor(r): return f"Motor reiniciado: procesos {', '.join(map(str, r['antes'])) or 'ninguno'} → {', '.join(map(str, r['despues'])) or 'ninguno'} · responde: {'sí' if r['responde'] else 'NO'} · tardó {r['tardo_s']} s."
def informe_ia(r): return f"IA reiniciada: procesos {', '.join(map(str, r['antes'])) or 'ninguno'} → {', '.join(map(str, r['despues'])) or 'ninguno'} · responde: {'sí' if r['responde'] else 'NO'} · tardó {r['tardo_s']} s."
def trabajo_sistema(j, p):
    a = p.get("accion"); res = {}; msg = ""
    try:
        if a == "motor": res = reiniciar_motor(j); msg = informe_motor(res)
        elif a == "ia": res = reiniciar_ia(j); msg = informe_ia(res)
        elif a == "cola":
            res = cancelar_trabajos(j); n = len(res["cancelados"])
            msg = (f"Cancelados {n} trabajo(s): {', '.join(res['cancelados'])}." + (" El motor se ha reiniciado para soltar la tarea." if res["motor_reiniciado"] else "") if n else "No había ningún trabajo en marcha.") + f" Restos borrados: {res['restos']['archivos']}."
        elif a == "liberar": res = liberar_espacio(j); msg = f"Espacio libre: {res['antes_gb']} GB → {res['despues_gb']} GB ({res['restos']} restos borrados, {res['liberado_mb']} MB)."
        elif a == "espacio": res = {"carpetas": espacio_ocupado(j)}; msg = "Medido. Estas son las carpetas que más ocupan (no se ha borrado nada)."
        elif a == "vigilante":
            inst = asegurar_vigilante(); res = {"instalado": inst, "lineas": ejecutar_vigilante()}
            msg = ("Vigilante " + inst + ". " if inst else "El vigilante ya estaba instalado y al día. ") + "Ha comprobado todo ahora mismo."
        elif a == "navegadores":
            res = cerrar_navegadores(j); a0, d0 = res["antes"], res["despues"]
            msg = (("Cerrados: " + ", ".join(res["cerrados"])) if res["cerrados"] else "No había Safari ni Chrome abiertos") + ((". No se dejaron cerrar: " + ", ".join(res["siguen"])) if res["siguen"] else "") + f". Memoria libre {a0['mem_libre']:.1f} → {d0['mem_libre']:.1f} GB · presión {PRESION_TXT.get(a0['presion'], '?')} → {PRESION_TXT.get(d0['presion'], '?')} · disco {a0['disco']:.1f} → {d0['disco']:.1f} GB."
        elif a == "apagar":
            a0 = recursos()
            if ACTIVO.get("crear") or ACTIVO.get("mejorar"): cancelar_trabajos(j)   # si estaba componiendo, primero se cancela el trabajo (si no, al ver el motor caído lo volvería a encender)
            antes, ok = parar_motor(); time.sleep(2); d0 = recursos(); _EST["t"] = 0; res = {"antes": antes, "parado": ok, "recursos_antes": a0, "recursos_despues": d0}
            if not ok: raise RuntimeError("No consigo apagar el motor (siguen los procesos " + ", ".join(map(str, pids_motor())) + "). Reinicia el Mac.")
            msg = ("Motor apagado (procesos " + (", ".join(map(str, antes)) or "ninguno") + f"). Memoria libre {a0['mem_libre']:.1f} → {d0['mem_libre']:.1f} GB · presión {PRESION_TXT.get(a0['presion'], '?')} → {PRESION_TXT.get(d0['presion'], '?')}. Se enciende solo al crear la próxima canción.")
        elif a == "fabrica": res = reiniciar_launchd("es.islandcrew.fabrica", j); msg = f"Trabajador reiniciado: proceso {res['antes']} → {res['despues']}."
        elif a == "app": upd(j, fase="reiniciando", pc=90, msg="Reiniciando el programa… la ventana se reconecta sola."); reiniciar_app(); return
        elif a == "todo":
            r1 = cancelar_trabajos(j); upd(j, pc=20)
            r2 = reiniciar_ia(j); upd(j, pc=45)
            r3 = None if r1["motor_reiniciado"] else reiniciar_motor(j); upd(j, pc=90)
            upd(j, fase="reiniciando", msg="Motor e IA reiniciados. Reiniciando el programa para empezar limpio…", res={"cola": r1, "ia": r2, "motor": r3 or r1.get("motor")}); reiniciar_app(); return
        else: raise RuntimeError("Acción desconocida.")
        upd(j, fase="listo", pc=100, ok=True, msg=msg, res=res); _SIS["t"] = 0
    except BaseException as e: upd(j, fase="fallo", ok=False, msg=msg_error(e))
    finally: ACTIVO["sistema"] = None
def ia_letra(titulo, estilo, idioma, tema, dur, ctx=None):
    try:
        modelo(); estilo = nombres_estilos(estilo) if "|" in str(estilo) or str(estilo).lower() in CAT else estilo
        ctx = ctx or {}; ids = ctx.get("ids") or [estilo]; guia, rap = guia_letra(ids); rap = rap or FORZAR_RAP["on"]; guia = guia if not FORZAR_RAP["on"] else (guia + " Se recitará en voz alta con flow rítmico: versos con ritmo marcado y rimas."); ac = ctx.get("acento"); dtxt = DIALECTOS.get(ac) if ac and ac != "neutro" else None
        if dtxt and idioma == "es" and ac in ("British", "American", "Brazilian Portuguese", "European Portuguese from Portugal", "French", "German", "Italian"): dtxt = None
        if dtxt: tema = f"{tema} DIALECTO OBLIGATORIO: escribe con el vocabulario y las expresiones de {dtxt}.".strip()
        aj = ajustes_leer(); os.environ["CB_POETA_NUBE"] = "0" if aj.get("poeta_nube") is False else "1"
        if aj.get("poeta") or (aj.get("poeta_nube") is not False and cl._clave_gemini()):
            l = cl.letra_poetica(titulo, estilo, idioma, tema, dur <= 100 if not rap else True, dtxt, guia, rap, bool(aj.get("actualidad")))
            fu = cl.FUENTES.get(titulo)
            if fu: fuentes_guardar(titulo, fu)
            return l
        return cl.letra_con_ollama(titulo, estilo, idioma, tema, dur <= 100 if not rap else True, dtxt, guia, rap, )
    except SystemExit as e: raise RuntimeError(msg_error(e))
def ia_titulo_tema(estilo, idioma):
    try:
        t = ollama_gen(f"Dame un título de canción ORIGINAL y una idea breve (una frase) para una canción de estilo {estilo} en {IDIOMAS.get(idioma, idioma)}. Responde SOLO con JSON así: {{\"titulo\":\"...\",\"tema\":\"...\"}}")
        m = re.search(r"\{.*\}", t, re.S); d = json.loads(m.group(0)) if m else {}
        if d.get("titulo"): return str(d["titulo"])[:80], str(d.get("tema") or "")[:200]
    except BaseException: pass
    return random.choice(TITULOS), random.choice(TEMAS)

def ia_artista(estilo, idioma):
    try:
        t = ollama_gen(f"Inventa UN nombre artístico original (1 a 3 palabras) para un cantante o grupo de {estilo}, que suene bien en {IDIOMAS.get(idioma, idioma)}. Sin nombres de artistas reales ni marcas. Responde SOLO con el nombre.", 1.0)
        t = t.strip().split("\n")[0].strip(" \"«»'*.")
        if 2 <= len(t) <= 40: return t
    except BaseException: pass
    return random.choice(["Luna Cabrera", "Los Vientos del Sur", "Mar Adentro", "Kiko Dunas", "Sal y Sol", "Nube Roja", "Isla Beat"])
def prompt_imagen(titulo, estilo, letra, animo):
    base = f"album cover art, {estilo} music, mood {', '.join(animo or [])}, title «{titulo}», no text, no letters, no words, cinematic, highly detailed, square composition"
    try:
        if letra and len(letra) > 40:
            t = ollama_gen("Lee esta letra de canción y describe en INGLÉS, en una sola frase de máximo 35 palabras, la escena visual más potente para su portada (personajes, lugar, luz, colores, atmósfera). Sin texto ni letras en la imagen. Responde SOLO con la frase.\n\n" + letra[:1800], 0.8)
            t = t.strip().split("\n")[0].strip(" \"")
            if len(t) > 15: return f"album cover art, {estilo} music, {t}, no text, no letters, cinematic lighting, highly detailed, square composition"
    except BaseException: pass
    return base
def azar(con_letra=True):
    ests = random.sample(list(CAT), random.choice([1, 1, 2, 3])); estilo = ests[0]; idioma = random.choice(["es", "es", "en", "it", "de"]); dur = random.choice([60, 90, 120, 150])
    titulo, tema = ia_titulo_tema(estilo, idioma); letra = ""
    if con_letra:
        try: letra = ia_letra(titulo, estilo, idioma, tema, dur, {"ids": ests})
        except BaseException: letra = ""
    return {"titulo": titulo, "estilo": estilo, "estilos": ests, "idioma": idioma, "tema": tema, "duracion": dur, "letra": letra, "tono": random.choice(["", "C major", "A minor", "G major", "D minor", "E minor", "F major"]), "compas": random.choice(["4/4", "4/4", "3/4", "6/8"]),
            "bpm": random.choice([0, 80, 90, 100, 110, 120]), "voz": random.choice(["hombre", "mujer", "duo", "auto"]), "energia": random.choice(["low", "medium", "high"]), "animo": random.sample(ANIMOS, 1), "instrumentos": []}

def lista_estilos(p):
    ids = [str(x).strip() for x in (p.get("estilos") or [p.get("estilo") or "pop"]) if str(x).strip()][:5]
    if (p.get("estilo_libre") or "").strip(): ids = (ids + [p["estilo_libre"].strip()])[:5]
    return ids or ["pop"]
def nombres_estilos(txt):
    return " + ".join((CAT.get(x.strip().lower()) or {}).get("nombre", x.strip()) for x in str(txt).split("|") if x.strip())
def tags_combinados(ids):
    tg = [tags_base(i, i.lower()) for i in ids]
    return tg[0] if len(tg) == 1 else f"seamless fusion of {len(tg)} genres: " + " + ".join(f"({t})" for t in tg)
def tags_base(estilo_in, estilo_id): return (CAT.get(estilo_id) or {}).get("tags") or ESTILOS.get(estilo_id, estilo_in)
TIPOS_JSON = json.dumps(TIPOS_NEGOCIO, ensure_ascii=False)
def grupos_estilos():
    g = {}
    for k, v in CAT.items(): g.setdefault(v["familia"], []).append([k, v["nombre"]])
    return {f: sorted(l, key=lambda x: x[1].lower()) for f, l in sorted(g.items())}
_GV = {}
def gvoz():
    if "m" not in _GV: _GV["m"] = _cargar("gv", "voz-gemini.py")
    return _GV["m"]
FORZAR_RAP = {"on": False}
def trabajo_crear(j, p):
    try:
        titulo = (p.get("titulo") or "").strip(); ids_est = lista_estilos(p); estilo_in = ids_est[0]; estilo_id = estilo_in.lower()
        _nom = " + ".join((CAT.get(i.lower()) or {}).get("nombre", i) for i in ids_est); _fam = (CAT.get(estilo_id) or {}).get("familia", "Pop")
        idioma = p.get("idioma") or "es"; tema = p.get("tema") or ""; es_jingle = p.get("formato") in ("jingle", "anuncio"); dur = min(240, max(20, int(p.get("duracion") or 120))); bpm = int(p.get("bpm") or 0); n = min(3, max(1, int(p.get("n") or 1))); inst = bool(p.get("instrumental"))
        rh = p.get("_rehacer"); fm.CANCELAR.clear()   # rh = «Rehacer mejor»: misma letra y estilo, toma nueva que solo sustituye a la original si es mejor
        vg = (p.get("voz_motor") == "gemini") and not inst; vg_pedida = vg
        resp = p.get("respaldo_motor") is not False and not rh   # voz de respaldo: si Gemini no puede grabar la voz (sin cuota en ninguna clave, sin conexión…), la canción sigue con la voz del propio motor en vez de fallar. «Rehacer mejor» no: allí lo que se quiere mejorar es la voz de Gemini
        aviso_vg = ""
        if vg and not gvoz().claves(): raise RuntimeError("Para la voz de Gemini hace falta la clave gratuita de Gemini (GEMINI_API_KEY en el proyecto).")
        FORZAR_RAP["on"] = bool(vg)
        letra = "[Instrumental]" if inst else (p.get("letra") or "").strip()
        if vg:   # antes de gastar nada: si la cuota gratuita DIARIA de la voz está agotada (en todas las claves), se dice YA (con la hora en que vuelve) y la canción sigue con la voz del motor en vez de arrancar y fallar a los minutos
            _sc = gvoz().sin_cuota(None if (not letra or es_borrador(letra)) else letra, p.get("voz_gemini") or "Puck", p.get("acento"), idioma, usar_cache=not rh)
            if _sc:
                if not resp: raise RuntimeError(_sc)
                vg = False; FORZAR_RAP["on"] = False; aviso_vg = gvoz().aviso_respaldo(_sc); upd(j, msg=aviso_vg + ": esta canción llevará la voz del propio motor de música.")
        if letra and not inst and not rh and es_borrador(letra):  # lo escrito es una idea/petición, no una letra: la IA compone la canción a partir de ella
            tema = (letra + " " + tema).strip(); letra = ""
            if not titulo: upd(j, fase="letra", pc=2, msg="Buscando un título con gancho para tu idea…"); titulo = ia_titulo_de(tema, _nom, idioma)
        if not titulo: upd(j, fase="letra", pc=2, msg="Inventando el título con IA…"); titulo, _tm = ia_titulo_tema(nombres_estilos("|".join(ids_est)), idioma); tema = tema or _tm
        if not t5_ok(): raise RuntimeError("El disco T5 EVO no está conectado. Conéctalo para guardar la música.")
        comprobar_antes(motor_cargado=modelo_cargado())   # guardián: si el Mac no aguanta el motor (disco o memoria), se para YA y explica qué hacer, antes de gastar tiempo en la letra
        letra_manual = bool(letra) and not inst; nota_rep = ""
        if letra_manual:
            # Rehacer una canción con su misma letra SÍ se puede. Lo único que no se deja es repetir una letra que YA está publicada en YouTube (el canal puede ser sancionado por contenido repetido)
            pub = None if rh else letra_publicada(letra)
            if pub: raise RuntimeError(f"Esa letra es igual o muy parecida a «{pub}», que ya está publicada en YouTube, y repetirla puede traer sanciones al canal. Cambia la letra o deja la caja vacía para que la IA escriba una nueva.")
            rep = None if rh else letra_repetida(letra)
            if rep: nota_rep = f" Esa letra ya la habías usado en «{rep}» (no está en YouTube): sube solo una de las dos."
            if n > 1 and not es_jingle: n = 1; upd(j, msg="Con una letra escrita por ti hago una sola versión (cada versión debe tener letra distinta).")
        if not letra: upd(j, fase="letra", pc=3, msg="Escribiendo la letra con IA…"); letra = letra_unica(titulo, _nom, idioma, tema, dur, lambda i: upd(j, msg=f"Letra demasiado parecida a otra existente; escribo una nueva (intento {i+2}/6)…"), {"ids": ids_est, "acento": p.get("acento")}); j["letra"] = letra
        descargar_ollama()  # libera ~5 GB de memoria antes de generar la música
        def encender_motor(pc=6):
            upd(j, fase="motor", pc=pc, msg="Arrancando el motor de música (la primera vez puede tardar unos minutos)…")
            try: cl.asegurar_acestep()
            except SystemExit as e: raise RuntimeError(msg_error(e))
        if not vg: encender_motor()   # con la voz de Gemini primero se graba la voz (solo necesita internet): si falla, no se gastan minutos ni memoria en encender el motor
        hechas = []
        for i in range(n):
            if i > 0 and not inst and not letra_manual:
                upd(j, fase="letra", msg=f"Escribiendo una letra nueva para la versión {i+1}…"); letra = letra_unica(titulo, _nom, idioma, tema, dur, None, {"ids": ids_est, "acento": p.get("acento")}); j["letra"] = letra
            plan_vg = None; dur_i = dur
            if vg:
                upd(j, fase="voz", pc=7, msg="Gemini graba la voz con el acento elegido…"); cnt = {}
                try: plan_vg = gvoz().preparar(letra, p.get("voz_gemini") or "Puck", p.get("acento"), bpm or 92, os.path.join(tempfile.gettempdir(), "cb-vg-" + str(int(time.time()))), lambda m: upd(j, msg=m), idioma=idioma, usar_cache=not rh, contador=cnt)
                except gvoz().VozNoDisponible as e_vg:   # sin cuota en ninguna clave, sin conexión, errores de Gemini…: lo ya grabado queda guardado y la canción sigue con la voz del motor
                    j["gem_n"] = j.get("gem_n", 0) + int(cnt.get("n") or 0)
                    if not resp: raise
                    vg = False; FORZAR_RAP["on"] = False; aviso_vg = gvoz().aviso_respaldo(e_vg)
                    upd(j, fase="motor", pc=8, msg=aviso_vg + ": sigo con la voz del propio motor de música para que no te quedes sin canción.")
                    encender_motor(8)
                else:
                    bpm = plan_vg["bpm"]; dur_i = plan_vg["duracion"]; j["gem_n"] = j.get("gem_n", 0) + int(plan_vg.get("peticiones") or 0)
                    encender_motor(9)   # la voz ya está grabada y es válida: ahora sí se enciende el motor para crear la base
            if not vg and not inst and not es_jingle:
                _nd = dur_para_letra(letra, dur_i, es_rap(ids_est))
                if _nd > dur_i: upd(j, msg=f"La letra necesita {_nd} s para cantarse entera: alargo la canción (antes {dur_i} s)."); dur_i = _nd
            base = 8 + i * (90 / n); ancho = 90 / n
            def hook(tid, meta, fase, pc, msg="", bib=None, base=base, ancho=ancho): upd(j, fase="generando", pc=int(min(97, base + ancho * (max(0, pc) / 100))), msg=(msg or "Generando…") + (f" · versión {i+1}/{n}" if n > 1 else ""))
            fm.progreso = hook
            ex = []
            estilo_vis = _nom or estilo_in
            _mtxt, _mkey = texto_modo(p)
            if _mtxt: ex.append("music in " + _mtxt + ", melody and harmony strictly following this scale")
            elif p.get("tono"): ex.append("key of " + p["tono"])
            if p.get("compas"): ex.append(p["compas"] + " time signature")
            ex += [x for x in (p.get("animo") or []) if x]; ex += [x + " instrument" for x in (p.get("instrumentos") or []) if x]
            if p.get("energia"): ex.append(p["energia"] + " energy")
            if es_jingle and not bpm: bpm = random.choice([100, 104, 108, 112, 118])
            JPRE = "advertising jingle, catchy memorable hook, polished professional studio production, bright clear lead vocal, tight arrangement, strong rhythmic groove, major key, radio-ready" if es_jingle else ""
            pet = {"prompt": (construir_caption(ids_est, JPRE, bpm, ex, True, idioma, p) + ". pure instrumental backing track with a clear pocket and space for a rapper, absolutely no vocals, no singing, no humming, no choir, no spoken words" if vg else caption_final(ids_est, JPRE, bpm, ex, inst, idioma, p, letra, _nom)), "lyrics": ("[Instrumental]" if vg else letra_cantada(letra, p, idioma)), "vocal_language": idioma, "audio_duration": dur_i, "thinking": False, "audio_format": "wav", "batch_size": 1, "seed": random.randint(1, 2**31 - 1), "use_random_seed": False,
                   "meta": {"titulo": titulo if n == 1 else f"{titulo} (v{i+1})", "estilo": re.sub(r"[^a-z0-9-]+", "-", estilo_id)[:30] or "libre", "formato": (p.get("formato") if es_jingle else "cancion"), "idioma": idioma, "marca": ""}}
            if _mkey: pet["key_scale"] = _mkey
            elif p.get("tono"): pet["key_scale"] = p["tono"]
            if p.get("compas"): pet["time_signature"] = p["compas"].split("/")[0]
            if bpm: pet["bpm"] = bpm
            tit_v = pet["meta"]["titulo"]
            try: ok = generar_seguro(pet, f"{i+1}/{n}", j)
            except SystemExit as e: raise RuntimeError(msg_error(e))
            if not ok: raise RuntimeError("El motor de música devolvió un error incluso después de reiniciarlo. Mira ~/IslandCrewAI/acestep.log o pulsa Sistema → Reiniciar motor.")
            ruta = fm.ULTIMA_RUTA
            if not vg and not inst and idioma in IDIOMA_EN:
                for _rep in range(2):   # si el motor mezcla otro idioma, se repite con otra semilla
                    upd(j, msg="Compruebo que toda la canción se canta en " + IDIOMA_EN.get(idioma, idioma).lower() + "…")
                    bien, malos = idioma_cantado(ruta, idioma)
                    if bien: break
                    upd(j, msg=f"He oído partes en otro idioma ({', '.join(m[0] for m in malos)}); la vuelvo a crear para que sea toda en el idioma elegido ({_rep + 2}/3)…")
                    try: os.remove(ruta)
                    except OSError: pass
                    pet["seed"] = random.randint(1, 2**31 - 1)
                    if not generar_seguro(pet, f"{i+1}/{n}", j): raise RuntimeError("El motor de música devolvió un error incluso después de reiniciarlo. Mira ~/IslandCrewAI/acestep.log o pulsa Sistema → Reiniciar motor.")
                    ruta = fm.ULTIMA_RUTA
            if vg and plan_vg:
                liberar_motor_para_mezclar(j)   # la base ya está hecha: el motor sobra y Demucs necesita esa memoria
                upd(j, fase="voz", pc=94, msg="Mezclando la voz de Gemini con la base (ajustando cada estrofa al ritmo)…")
                base_i = ruta[:-4] + "-base.wav"; shutil.move(ruta, base_i); r_m = gvoz().mezclar(plan_vg, base_i, ruta, VOZ_PY)
                upd(j, msg=f"Voz mezclada: {r_m['estrofas']} de {r_m['de']} estrofas a {r_m['bpm']} BPM.")
                try: os.remove(base_i)
                except OSError: pass
                shutil.rmtree(plan_vg["carpeta"], ignore_errors=True)
            cl.salida(ruta, tit_v, estilo_vis, idioma)
            if rh:   # «Rehacer mejor»: se compara la toma nueva con la original (medidas de verdad) y solo se sustituye si es mejor
                upd(j, fase="mejora", pc=92, msg="Comparando la toma nueva con la original…")
                inf = aplicar_rehacer(j, rh["archivo"], ruta, idioma, dur_i, inst); j["msg_final"] = inf["msg"]; j["informe"] = inf; hechas.append(inf.get("archivo") or rh["archivo"]); continue
            mp3 = ruta[:-4] + ".mp3"; fin = mp3 if os.path.exists(mp3) else ruta; arch = os.path.basename(fin)
            num, ico, icl = siguiente_numero(); dseg = duracion_seg(fin); sha = huella_sha(fin)
            datos = {"pieza": num, "numero": ico, "licencia": icl, "duracion_seg": dseg, "sha256": sha}
            try: open(ruta[:-4] + "-ficha.txt", "w", encoding="utf8").write(ficha_texto({"titulo": tit_v, "estilo": estilo_vis, "idioma": idioma, "creada": time.strftime("%d/%m/%Y %H:%M"), "letra": "", **datos}, completa=True))
            except OSError: pass
            d = lib_leer(); d.insert(0, {"archivo": arch, "titulo": tit_v, "estilo": estilo_vis, "idioma": idioma, "creada": time.strftime("%Y-%m-%d %H:%M"), "letra": letra, "youtube": None, "familia": _fam, "estilos": ids_est, **datos, **({"tipo": "jingle", "negocio": p.get("negocio")} if es_jingle else {}), **({"voz_respaldo": aviso_vg} if aviso_vg else {}), "ops": {k: p.get(k) for k in ("voz_motor", "voz_gemini", "tono", "modo", "compas", "bpm", "voz", "acento", "animo", "instrumentos", "energia", "tema", "duracion") if p.get(k)}}); lib_guardar(d); hechas.append(arch)
            if plan_vg:
                try: gvoz().consumir(plan_vg)   # la canción ya está guardada: las estrofas que se guardaron por si fallaba ya no hacen falta
                except Exception: pass
            if not inst: registrar_letra(tit_v, letra, arch)   # solo ahora, con la canción ya guardada: si el intento falla antes (memoria, disco, motor), la letra queda libre para volver a usarla
        vc = nombre_voz(p.get("voz_clon")) if p.get("voz_clon") else ""
        if vc and hechas and not inst:
            for q, arch_h in enumerate(list(hechas)):
                k = {}; ct = threading.Thread(target=trabajo_voz, args=(k, {"orden": "cantar", "archivo": arch_h, "voz": vc, "tono": int(p.get("voz_clon_tono") or 0)}), daemon=True); ct.start()
                while ct.is_alive():
                    upd(j, fase="voz", pc=min(99, 90 + int(k.get("pc", 0) / 12 + q * 8 / max(1, len(hechas)))), msg=f"Pasando la canción {q+1}/{len(hechas)} a tu voz «{vc}»… " + str(k.get("msg", ""))[-70:]); time.sleep(2)
                if k.get("ok") is False: upd(j, msg="La canción está hecha, pero no pude pasarla a tu voz: " + str(k.get("msg", ""))[:200])
        gem_txt = ""
        if vg_pedida:   # el medidor de Gemini al terminar: cuántas peticiones gastó ESTA canción y cuántas lleva el día (así se ve lo que se consume de verdad)
            try: gem_txt = (f" {aviso_vg}: esta canción lleva la voz del propio motor de música." if aviso_vg else "") + f" Gemini: {('ninguna petición nueva' if not j.get('gem_n') else str(j['gem_n']) + ' petición(es)')} en esta canción · hoy van {gvoz().resumen_uso()['total']}."
            except Exception: gem_txt = (f" {aviso_vg}: esta canción lleva la voz del propio motor de música." if aviso_vg else "")
        upd(j, fase="listo", pc=100, ok=True, msg=j.get("msg_final") or (f"Listo: {len(hechas)} canción(es) en tu biblioteca." + nota_rep + gem_txt), res=hechas)
    except BaseException as e: upd(j, fase="fallo", ok=False, msg=msg_error(e))
    finally:
        ACTIVO["crear"] = None; ULTIMO_MOTOR["t"] = time.time()
        try: limpiar_temporales(120)
        except Exception: pass

# ═══════════ MEJORAR CANCIONES · «Remasterizar» (segundos, sin IA) y «Rehacer mejor» (tomas nuevas; solo sustituye si mejora) ═══════════
OBJ_LUFS = -14.0   # volumen de referencia de YouTube y Spotify
ORIG_DIR = os.path.join(SALIDA, "originales")   # copias de las versiones anteriores (no salen en la biblioteca)
def _ts(): return datetime.datetime.now().strftime("%Y%m%d-%H%M%S%f")
def medir_audio(ruta):
    """Mide un audio DE VERDAD con ffmpeg: volumen (LUFS), pico (dBFS), rango dinámico (LU), segundos de silencio y duración. None si no se puede."""
    if not (shutil.which("ffmpeg") and os.path.isfile(ruta)): return None
    d = tempfile.mkdtemp(prefix="cb-med-")   # copia local: macOS puede negarle a ffmpeg el acceso directo al disco externo
    try:
        l = os.path.join(d, "a" + os.path.splitext(ruta)[1].lower()); shutil.copyfile(ruta, l)
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", l, "-af", "ebur128=peak=true:framelog=quiet,silencedetect=noise=-45dB:d=2", "-f", "null", "-"], capture_output=True, text=True, timeout=300).stderr
        def num(pat):
            m = re.findall(pat, r); return float(m[-1]) if m else None
        t = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", r)
        return {"lufs": num(r"\n\s+I:\s+(-?\d+\.?\d*) LUFS"), "lra": num(r"\n\s+LRA:\s+(-?\d+\.?\d*) LU"), "pico": num(r"\n\s+Peak:\s+(-?\d+\.?\d*) dBFS"),
                "silencio_s": round(sum(float(x) for x in re.findall(r"silence_duration: (\d+\.?\d*)", r)), 1), "dur": (int(t.group(1)) * 3600 + int(t.group(2)) * 60 + float(t.group(3))) if t else 0.0}
    except Exception: return None
    finally: shutil.rmtree(d, ignore_errors=True)
def puntuar(m, idioma_ok=True, dur_obj=0):
    """Nota técnica de 0 a 100 (solo mide lo medible; la última palabra es tu oído): idioma cantado correcto, canción completa, sin huecos de silencio, volumen audible y con dinámica."""
    if not m or m.get("lufs") is None: return 0.0
    pts = 100.0
    if idioma_ok is False: pts -= 40
    if dur_obj and m["dur"] < 0.8 * dur_obj: pts -= 25
    pts -= min(25.0, m["silencio_s"] * 2)
    if m["lufs"] < -26: pts -= 15
    if (m.get("pico") if m.get("pico") is not None else -9) > -0.1: pts -= 5
    if (m.get("lra") if m.get("lra") is not None else 9) < 2.5: pts -= 5
    return round(max(0.0, pts), 1)
def remasterizar_audio(origen, destino):
    """Masteriza origen (wav o mp3) y escribe destino (mp3 de 256 kbps): quita graves inaudibles, pega suavemente la dinámica, sube a -14 LUFS en dos pasadas,
    limita los picos y pone fundidos cortos contra clics. Devuelve la medición del resultado."""
    d = tempfile.mkdtemp(prefix="cb-rm-")
    try:
        l = os.path.join(d, "in" + os.path.splitext(origen)[1].lower()); shutil.copyfile(origen, l); dur = duracion_seg(l)
        pre = "highpass=f=30,acompressor=threshold=-20dB:ratio=1.8:attack=30:release=300:makeup=1"
        r1 = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", l, "-af", f"{pre},loudnorm=I={OBJ_LUFS}:TP=-1.0:LRA=11:print_format=json", "-f", "null", "-"], capture_output=True, text=True, timeout=900).stderr
        try: mj = json.loads(r1[r1.rindex("{"): r1.rindex("}") + 1]); float(mj["input_i"])
        except (ValueError, KeyError): raise RuntimeError("No pude medir el volumen de la canción (¿está en silencio?).")
        ln = f"loudnorm=I={OBJ_LUFS}:TP=-1.0:LRA=11:measured_I={mj['input_i']}:measured_TP={mj['input_tp']}:measured_LRA={mj['input_lra']}:measured_thresh={mj['input_thresh']}:offset={mj['target_offset']}:linear=true"
        fin = f"afade=t=in:d=0.02,afade=t=out:st={max(0.0, dur - 0.8):.2f}:d=0.8"; out = os.path.join(d, "out.mp3")
        r2 = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", l, "-af", f"{pre},{ln},alimiter=limit=0.85:level=0,{fin}", "-ar", "44100", "-codec:a", "libmp3lame", "-b:a", "256k", out], capture_output=True, text=True, timeout=900)
        if r2.returncode != 0 or not os.path.isfile(out): raise RuntimeError("ffmpeg no pudo masterizar: " + (r2.stderr or "")[-200:])
        res = medir_audio(out); shutil.copyfile(out, destino); return res
    finally: shutil.rmtree(d, ignore_errors=True)
def anotar_mejora(e, tipo, antes, despues, **x):
    r = lambda m: {k: m.get(k) for k in ("lufs", "pico", "lra", "silencio_s")} if m else None
    e["mejoras"] = ((e.get("mejoras") or []) + [{"fecha": time.strftime("%Y-%m-%d %H:%M"), "tipo": tipo, "antes": r(antes), "despues": r(despues), **x}])[-10:]
def remaster_en_sitio(stem, e, j=None):
    """Remasteriza la canción dejando COPIA de la versión anterior (para poder volver atrás) y anota antes/después en la biblioteca. Parte del WAV sin pérdidas si existe."""
    mp3 = os.path.join(SALIDA, stem + ".mp3"); wav = os.path.join(SALIDA, stem + ".wav"); fuente = wav if os.path.isfile(wav) else mp3
    if not os.path.isfile(fuente): raise RuntimeError("No encuentro el audio de esta canción.")
    _say(j, "Midiendo el audio original…"); antes = medir_audio(mp3 if os.path.isfile(mp3) else fuente)
    _say(j, "Masterizando: limpieza, volumen a -14 LUFS y limitador…", pc=40); nuevo = mp3 + ".nuevo"
    try:
        despues = remasterizar_audio(fuente, nuevo)
        if not despues or despues.get("lufs") is None or not (-16.5 <= despues["lufs"] <= -11.5): raise RuntimeError(f"El resultado no quedó bien ({(despues or {}).get('lufs')} LUFS); no se cambia nada.")
        if antes and abs(despues["dur"] - antes["dur"]) > 1.0: raise RuntimeError("El resultado dura distinto que el original; no se cambia nada.")
        if os.path.isfile(mp3): os.makedirs(ORIG_DIR, exist_ok=True); shutil.copy2(mp3, os.path.join(ORIG_DIR, f"{stem}.remaster-{_ts()}.mp3"))
        os.replace(nuevo, mp3)
    finally:
        try: os.remove(nuevo)
        except OSError: pass
    e["archivo"] = stem + ".mp3"; e["sha256"] = huella_sha(mp3); e["duracion_seg"] = duracion_seg(mp3); anotar_mejora(e, "remasterizada", antes, despues); return antes, despues
def deshacer_mejora(stem, e):
    """Vuelve a la versión anterior (la última copia guardada). La versión actual también se guarda, así que se puede ir y volver."""
    grupos = {}
    for f in (os.listdir(ORIG_DIR) if os.path.isdir(ORIG_DIR) else []):
        m = re.match(re.escape(stem) + r"\.([a-z]+)-(\d{8}-\d{12})\.(mp3|wav)$", f)
        if m: grupos.setdefault((m.group(2), m.group(1)), []).append((m.group(3), f))
    if not grupos: raise RuntimeError("Esta canción no tiene ninguna versión anterior guardada.")
    clave = max(grupos); ts = _ts()
    for ext, f in grupos[clave]:
        actual = os.path.join(SALIDA, f"{stem}.{ext}")
        if os.path.isfile(actual): shutil.move(actual, os.path.join(ORIG_DIR, f"{stem}.deshecha-{ts}.{ext}"))
        shutil.move(os.path.join(ORIG_DIR, f), actual)
    mp3 = os.path.join(SALIDA, stem + ".mp3"); e["archivo"] = stem + ".mp3"; e["sha256"] = huella_sha(mp3); e["duracion_seg"] = duracion_seg(mp3)
    anotar_mejora(e, "versión anterior recuperada", None, medir_audio(mp3)); return clave[1]
def stems_con_respaldo():
    try: return {re.sub(r"\.[a-z]+-\d{8}-\d{12}$", "", os.path.splitext(f)[0]) for f in os.listdir(ORIG_DIR) if f.lower().endswith((".mp3", ".wav"))}
    except OSError: return set()
def aplicar_rehacer(j, arch, ruta_wav, idioma, dur_obj, inst=False):
    """Compara la toma nueva con la original (medidas DE VERDAD con ffmpeg y con el reconocedor de voz) y solo sustituye si la nueva es mejor; después la remasteriza."""
    d = lib_leer(); e = lib_ent(d, arch)
    if e is None: raise RuntimeError("La canción original ya no está en la biblioteca.")
    stem = os.path.splitext(arch)[0]; nstem = os.path.splitext(os.path.basename(ruta_wav))[0]
    mp3_o, wav_o = os.path.join(SALIDA, stem + ".mp3"), os.path.join(SALIDA, stem + ".wav"); mp3_n, wav_n = os.path.join(SALIDA, nstem + ".mp3"), ruta_wav
    fo = mp3_o if os.path.isfile(mp3_o) else wav_o; fn = mp3_n if os.path.isfile(mp3_n) else wav_n
    _say(j, "Midiendo la canción original y la toma nueva…", pc=90); mo, mn = medir_audio(fo), medir_audio(fn); io = nn = True
    if not inst and idioma in IDIOMA_EN:
        _say(j, "Escuchando las dos para comprobar el idioma cantado…", pc=93); io = idioma_cantado(fo, idioma)[0]; nn = idioma_cantado(fn, idioma)[0]
    po, pn = puntuar(mo, io, dur_obj), puntuar(mn, nn, dur_obj)
    inf = {"puntos_antes": po, "puntos_despues": pn, "idioma_ok_antes": io, "idioma_ok_despues": nn, "sustituida": False, "archivo": stem + ".mp3" if os.path.isfile(mp3_o) else arch}
    if mn and pn > po + 2:
        os.makedirs(ORIG_DIR, exist_ok=True); ts = _ts()
        for ext, f_o in ((".mp3", mp3_o), (".wav", wav_o)):
            if os.path.isfile(f_o): shutil.move(f_o, os.path.join(ORIG_DIR, f"{stem}.rehecha-{ts}{ext}"))
        if os.path.isfile(mp3_n): shutil.move(mp3_n, mp3_o)
        shutil.move(wav_n, wav_o)
        try: os.remove(os.path.join(SALIDA, nstem + "-ficha.txt"))
        except OSError: pass
        e["archivo"] = stem + ".mp3"; e["sha256"] = huella_sha(mp3_o); e["duracion_seg"] = duracion_seg(mp3_o); anotar_mejora(e, "rehecha", mo, mn, puntos_antes=po, puntos_despues=pn)
        try: remaster_en_sitio(stem, e, j)
        except BaseException as ex: inf["aviso_remaster"] = msg_error(ex)
        lib_guardar(d); inf.update(sustituida=True, archivo=e["archivo"])
        inf["msg"] = f"Toma nueva MEJOR ({pn} frente a {po} puntos): ha sustituido a la original, que sigue guardada (botón «Volver a la anterior»)." + (f" Remasterizado: {inf['aviso_remaster']}" if inf.get("aviso_remaster") else " Ya está remasterizada a -14 LUFS.")
    else:
        for q in (mp3_n, wav_n, os.path.join(SALIDA, nstem + "-ficha.txt")):
            try: os.remove(q)
            except OSError: pass
        inf["msg"] = f"La toma nueva no mejoró ({pn} frente a {po} puntos): se queda la original sin tocar. Puedes volver a pulsar «Rehacer mejor» para otra toma."
    return inf
def p_de_entrada(e):
    """Reconstruye los ajustes con los que se creó una canción (para rehacerla con la misma letra, estilo e idioma)."""
    o = dict(e.get("ops") or {}); letra = (e.get("letra") or "").strip()
    p = {**o, "titulo": e.get("titulo") or "", "estilo": e.get("estilo") or "pop", "idioma": e.get("idioma") or "es", "letra": letra, "n": 1, "duracion": o.get("duracion") or e.get("duracion_seg") or 120, "instrumental": (not letra) or letra == "[Instrumental]"}
    if e.get("estilos"): p["estilos"] = e["estilos"]
    if e.get("tipo") == "jingle": p.update(formato="anuncio", negocio=e.get("negocio"))
    return norm_idioma(p)
def trabajo_mejorar(j, p):
    try:
        arch = os.path.basename(p.get("archivo") or ""); modo = p.get("modo"); stem = os.path.splitext(arch)[0]; d = lib_leer(); e = lib_ent(d, arch)
        if e is None: raise RuntimeError("No encuentro esa canción en la biblioteca.")
        if not t5_ok(): raise RuntimeError("El disco T5 EVO no está conectado. Conéctalo para mejorar la música.")
        if not shutil.which("ffmpeg"): raise RuntimeError("Falta ffmpeg en este Mac (brew install ffmpeg).")
        f = lambda x: "?" if x is None else x
        if modo == "remasterizar":
            upd(j, fase="mejora", pc=10, msg="Empezando la remasterización…"); a, b = remaster_en_sitio(stem, e, j); lib_guardar(d)
            upd(j, fase="listo", pc=100, ok=True, msg=f"Remasterizada. Volumen {f((a or {}).get('lufs'))} → {f(b.get('lufs'))} LUFS · pico {f((a or {}).get('pico'))} → {f(b.get('pico'))} dBFS. La versión anterior queda guardada («Volver a la anterior»).", res={"antes": a, "despues": b})
        elif modo == "deshacer":
            upd(j, fase="mejora", pc=30, msg="Recuperando la versión anterior…"); ts = deshacer_mejora(stem, e); lib_guardar(d)
            upd(j, fase="listo", pc=100, ok=True, msg="Hecho: has vuelto a la versión anterior. Si pulsas otra vez, vuelves a la más nueva.", res={"copia": ts})
        else: raise RuntimeError("Modo desconocido.")
    except BaseException as ex: upd(j, fase="fallo", ok=False, msg=msg_error(ex))
    finally: ACTIVO["mejorar"] = None

def titulo_tecnico(t):
    """«trap · cancion · es», «Sin título 1523»…: nombres de archivo, no títulos de canción."""
    t = (t or "").strip().lower()
    return (not t) or bool(re.match(r"^[\w\- ]+ · (cancion|jingle[\w\-]*|audio|narrado)( · \w+)?$", t)) or t.startswith("sin título") or bool(re.match(r"^\d{8}-\d{6}", t))
def poner_portada(e, st, ts):
    c = os.path.join("portadas", st, ts) if ts else os.path.join("portadas", st)
    e["portada"] = os.path.join(c, "portada-3000-con-texto.jpg"); e["portada_yt"] = os.path.join(c, "youtube-1280x720.jpg"); e["portada_sel"] = ts; e["portada_v"] = ts or 0
    e["portada_ok"] = any(x["ts"] == ts and x.get("ok") for x in e.get("portadas", []))
def trabajo_portada(j, p):
    try:
        arch = os.path.basename(p.get("archivo") or ""); st = os.path.splitext(arch)[0]; d = lib_leer(); e = next((x for x in d if x.get("archivo") == arch), None)
        if e is None: e = {"archivo": arch, "titulo": st}; d.insert(0, e)
        titulo = (p.get("titulo") or e.get("titulo") or st).strip(); artista = (p.get("artista") or e.get("artista") or "").strip()
        est = e.get("estilo") or ""; fam = e.get("familia") or next((v["familia"] for v in CAT.values() if v["nombre"] == est), "Pop")
        base_c = os.path.join(SALIDA, "portadas", st); ts = str(int(time.time() * 1000)); carpeta = os.path.join(base_c, ts); os.makedirs(carpeta, exist_ok=True); foto = None
        if p.get("foto"):
            import base64; raw = p["foto"].split(",", 1)[-1]; foto = os.path.join(base_c, "foto-original.jpg"); open(foto, "wb").write(base64.b64decode(raw))
        if not foto and p.get("reusar") and os.path.isfile(os.path.join(base_c, "foto-original.jpg")): foto = os.path.join(base_c, "foto-original.jpg")
        otra = None
        if p.get("usar_letra") or p.get("ia_imagen"):
            upd(j, pc=15, msg="La IA está pensando qué escena dibujar con tu letra…"); pr = prompt_imagen(titulo, est, e.get("letra") or "", (e.get("ops") or {}).get("animo")); j["prompt"] = pr
            upd(j, pc=30, msg="Creando la imagen con IA (internet, gratis; tarda hasta 1-2 min)…"); otra = pt.imagen_ia(pr, random.randint(1, 10**6))
            if otra is None: upd(j, msg="No pude crear la imagen por IA (¿sin internet?). Sigo con arte generativo propio…")
        upd(j, pc=65, msg="Componiendo la portada y los formatos para cada plataforma…")
        if completar_registro(e): pass
        if titulo_tecnico(titulo):
            upd(j, pc=10, msg="Inventando un título de verdad para la canción…"); titulo, _tm = ia_titulo_tema(est or "pop", e.get("idioma") or "es")
        if not artista: upd(j, msg="Inventando el nombre del artista…"); artista = ia_artista(est or "pop", e.get("idioma") or "es")
        res = pt.crear(carpeta, titulo, artista, fam, est, foto, p.get("look") or "auto", otra, float(p.get("fuerza") or 0.4), numero=e.get("numero"))
        e["titulo"] = titulo; e["artista"] = artista; e.setdefault("portadas", [])
        if e.get("portada") and not e["portadas"]: e["portadas"] = [{"ts": "", "ok": bool(e.get("portada_ok"))}]
        e["portadas"].append({"ts": ts, "ok": False}); poner_portada(e, st, ts)
        d = [x for x in d if x.get("archivo") != arch]; d.insert(0, e); lib_guardar(d)
        upd(j, fase="listo", pc=100, ok=True, msg="Portada lista: 3000×3000, Spotify, YouTube, Instagram e historias. Están en la carpeta «portadas» del disco.", res=list(res))
    except BaseException as ex: upd(j, fase="fallo", ok=False, msg=msg_error(ex))
    finally: ACTIVO["portada"] = None

TITULAR = "Maximiliano Olmos Sánchez · Island Crew Marketing"
def ficha_texto(e, completa=False):
    dur = mmss(e["duracion_seg"]) if e.get("duracion_seg") else ""; ops = e.get("ops") or {}
    tec = " · ".join(str(x) for x in [ops.get("tono"), ops.get("modo"), ops.get("compas"), ops.get("bpm") and f"{ops['bpm']} BPM", ops.get("voz"), *(ops.get("animo") or [])] if x)
    ei = " · ".join(x for x in [e.get("estilo") and f"Estilo: {e['estilo']}", e.get("idioma") and f"Idioma: {e['idioma']}"] if x)
    L = ["━━━━━━━━━━━━━━━━━━━━", "FICHA DE CREACIÓN · ISLAND CREW MUSIC", "━━━━━━━━━━━━━━━━━━━━", f"Título: {e.get('titulo','')}"]
    if e.get("artista"): L.append(f"Artista: {e['artista']}")
    L.append(f"Nº de registro de la pieza: {e.get('numero') or 'pendiente'}"); L.append(f"Nº de licencia: {e.get('licencia') or 'pendiente'}")
    if dur: L.append(f"Duración: {dur}")
    if ei: L.append(ei)
    if tec: L.append(f"Detalles: {tec}")
    if e.get("creada"): L.append(f"Creada: {e['creada']}")
    if e.get("sha256"): L.append(f"Huella digital (SHA-256): {e['sha256'][:32]}…")
    fu = fuentes_de(e.get("titulo"))
    if fu: L += ["Inspirada en titulares de actualidad (solo como inspiración):"] + [f"- {x['titular']}" + (f" ({x['enlace']})" if x.get("enlace") else "") for x in fu]
    L += [f"Titular de todos los derechos: {TITULAR}", "Creación asistida por IA.", "Todos los derechos reservados.", "Para usarla: hola@islandcrew.es (cita el número de licencia)."]
    return "\n".join(L) + "\n"

def titulo_viral(e):
    """Título corto y magnético con IA local; si la IA no está, uno de plantilla."""
    base = e.get("titulo") or "Sin título"; est = (e.get("estilo") or "").strip()
    try:
        t = ollama_gen(f"Escribe UN solo título de YouTube viral, de máximo 60 caracteres, para una canción llamada «{base}» de estilo {est}. Que despierte curiosidad o emoción, sin mentir, sin comillas, sin hashtags. Responde SOLO con el título.", 0.9)
        t = t.strip().split("\n")[0].strip(" \"«»'*"); 
        if 8 <= len(t) <= 80: return t
    except BaseException: pass
    return f"{base} 🎧 {est.title()} que se te pega" if est else f"{base} 🎧 Música original"
def descripcion_yt(e):
    base = e.get("titulo") or "esta canción"; est = e.get("estilo") or "música"
    gancho = f"🎧 «{base}» — {est} original. Dale al play, súbelo y cuéntame en comentarios qué sentiste.\n👉 Suscríbete para no perderte la próxima pieza."
    tags = " ".join("#" + re.sub(r"[^A-Za-z0-9ÁÉÍÓÚáéíóúñÑ]", "", x) for x in [est, "MusicaOriginal", "IslandCrew", "CabraBeats", "MusicaIA", e.get("idioma") == "es" and "MusicaEnEspañol" or "NewMusic"] if x and re.sub(r"[^A-Za-z0-9]", "", str(x)))
    autoria = f"✍️ Obra 100% original de Maximiliano Olmos Sánchez.\n🐐 Creada con Cabra Beats, el software de creación musical de Island Crew para negocios y todo tipo de proyectos (islandcrew.es)."
    cola = f"\n\n{autoria}\n\n{tags}"; cabeza = f"{gancho}\n\n{ficha_texto(e)}"
    lt = (e.get("letra") or "").strip(); letra = ""
    if lt and lt.lower() != "[instrumental]":
        sitio = 4900 - len(cabeza) - len(cola) - len("\n\n📝 LETRA COMPLETA\n") - 400  # margen para los créditos que añade YouTube
        letra = "\n\n📝 LETRA COMPLETA\n" + (lt if len(lt) <= sitio else lt[:max(sitio, 0)].rsplit("\n", 1)[0] + "\n…")
    return cabeza + letra + cola
UNIV_F = os.path.join(SALIDA, "universos-usados.json")
def universos_usados():
    try: return json.load(open(UNIV_F, encoding="utf8"))
    except BaseException: return []
def registrar_universo(firma):
    try: d = universos_usados(); d.append(firma); json.dump(d[-500:], open(UNIV_F, "w", encoding="utf8"))
    except BaseException: pass
CLIPOPS = {"estilos": [[k, v["nombre"]] for k, v in vc.ESTILOS_LETRA.items()], "grades": [[k, v[0]] for k, v in vc.GRADES.items()], "fuentes": [[k, k.capitalize()] for k in vc.FUENTE if os.path.isfile(vc.FUENTE[k])],
           "pos": [["abajo", "Abajo"], ["centro", "Centro"], ["arriba", "Arriba"], ["izquierda", "Abajo a la izquierda"]], "anim": [["fundido", "Fundido"], ["subida", "Sube"], ["bajada", "Baja"]]}
def aplicar_universo(u, f):
    f = {k: v for k, v in (f or {}).items() if v not in (None, "")}
    if f.get("estilo_letra") in vc.ESTILOS_LETRA:
        st = vc.ESTILOS_LETRA[f["estilo_letra"]]; u["estilo_letra"] = f["estilo_letra"]; u["estilo_nombre"] = st["nombre"]
        if not f.get("fuente"): u["fuente"] = vc.fuente_ok(st["fuentes"][0]) if u["fuente"] not in st["fuentes"] else u["fuente"]
        u["pos"] = st["pos"] if not f.get("pos") else u["pos"]; u["anim"] = st["anim"] if not f.get("anim") else u["anim"]
    if f.get("fuente") in vc.FUENTE: u["fuente"] = vc.fuente_ok(f["fuente"])
    if f.get("grade") in vc.GRADES: u["grade"] = f["grade"]; u["grade_nombre"] = vc.GRADES[f["grade"]][0]
    if f.get("pos") in ("abajo", "centro", "arriba", "izquierda"): u["pos"] = f["pos"]
    if f.get("anim") in ("fundido", "subida", "bajada"): u["anim"] = f["anim"]
    if f.get("grano") is not None: u["grano"] = max(0, min(20, int(f["grano"])))
    if f.get("barras") is not None: u["barras"] = bool(f["barras"])
    return u
def clip_universo(e, nuevo=False, forzar=None):
    c = e.setdefault("clip", {}); u = c.get("universo")
    if nuevo or not u:
        u = vc.universo(e, universos_usados()); c["videos"] = c.get("videos") or {}
        shutil.rmtree(os.path.join(SALIDA, "videos", os.path.splitext(e["archivo"])[0], "escenas"), ignore_errors=True)
    u = aplicar_universo(dict(u), forzar); c["universo"] = u; return u
def trabajo_clip(j, p):
    try:
        arch = os.path.basename(p.get("archivo") or ""); st = os.path.splitext(arch)[0]; d = lib_leer(); e = next((x for x in d if x.get("archivo") == arch), None)
        if e is None: raise RuntimeError("No encuentro esa canción.")
        audio = os.path.join(SALIDA, arch)
        if not os.path.isfile(audio): raise RuntimeError("No encuentro el audio de la canción.")
        if not (e.get("letra") or "").strip() or (e.get("letra") or "").strip().lower() == "[instrumental]": e = dict(e, letra="[Verse]\n" + (e.get("titulo") or "Música"))
        fm_ = p.get("formato") if p.get("formato") in ("h", "v") else "h"; previa = bool(p.get("previa"))
        u = clip_universo(lib_ent(d, arch) or e, bool(p.get("nuevo_universo")), p.get("forzar")); t5 = os.path.join(SALIDA, "videos", st)
        upd(j, fase="video", pc=1, msg="Preparando el videoclip…")
        def prog(pc, m=""): upd(j, pc=int(pc), msg=m or j.get("msg"))
        r = vc.montar(audio, e["letra"], e, u, os.path.join(t5, "previa.mp4" if previa else f"clip-{fm_}.mp4"), t5, fm_, previa, llm=lambda pr, t: ollama_gen(pr, t), fallback=lambda t, pal, sm: pt.arte_generativo(t, pal, sm),
                      progreso=prog, idioma=e.get("idioma") or "es", n_escenas=int(p.get("n_escenas") or 8), intro=(float(p["intro"]) if p.get("intro") not in (None, "") else None), desfase=float(p.get("desfase") or 0), dur_audio=e.get("duracion_seg"))
        d = lib_leer(); en = lib_ent(d, arch)
        if en is not None:
            c = en.setdefault("clip", {}); c["universo"] = u; c.setdefault("videos", {}); c["mundo"] = r.get("mundo") or u.get("mundo", ""); c["v"] = int(time.time()); c["ajustes"] = {"formato": fm_, "n_escenas": int(p.get("n_escenas") or 8), "intro": p.get("intro"), "desfase": p.get("desfase") or 0}
            if previa: c["previa"] = os.path.join("videos", st, "previa.mp4")
            else: c["videos"][fm_] = os.path.join("videos", st, f"clip-{fm_}.mp4"); registrar_universo(u["firma"])
            lib_guardar(d)
        nota = f" OJO: {r['fallos']} de {r['escenas']} escenas no se pudieron crear con IA (internet lento o servicio saturado) y se repitieron imágenes. Pulsa «Crear videoclip» otra vez y solo se reintentan esas." if r.get("fallos") else ""
        ns = f" Letra sincronizada: {r.get('sync')}." if str(r.get("sync", "")).startswith("exacta") else f" OJO: letra con sincronía ESTIMADA ({r.get('aviso_sync') or 'sin reconocedor'}); ajusta con «Adelantar/retrasar»."
        upd(j, fase="listo", pc=100, ok=True, msg=("Vista previa lista (24 s)." if previa else "¡Videoclip terminado! Lo tienes en la caja de la canción.") + ns + nota)
    except BaseException as ex: upd(j, fase="fallo", ok=False, msg=msg_error(ex))
    finally: ACTIVO["video"] = None
def lib_ent(d, arch): return next((x for x in d if x.get("archivo") == arch), None)
def trabajo_youtube(j, archivo, publico, clip=None, programar=None):
    try:
        y = yt(); ruta = os.path.join(SALIDA, os.path.basename(archivo))
        if not os.path.exists(ruta): raise RuntimeError("No encuentro ese archivo en tu biblioteca.")
        d = lib_leer(); e = next((x for x in d if x.get("archivo") == os.path.basename(archivo)), {"titulo": os.path.splitext(os.path.basename(archivo))[0], "archivo": os.path.basename(archivo)})
        if completar_registro(e): d = [x for x in d if x.get("archivo") != e["archivo"]]; d.insert(0, e); lib_guardar(d)
        reg = y.cargar(y.REGISTRO, {}); h = y.huella(ruta)
        if h in reg: upd(j, fase="listo", pc=100, ok=True, msg="Ya estaba subida a YouTube (no se repite): " + reg[h]["url"], res=reg[h]["url"]); return
        rep = letra_publicada(e.get("letra"), e.get("archivo"))   # la protección contra letras repetidas está aquí, donde está el riesgo real: publicar
        if rep: raise RuntimeError(f"No la subo: su letra es igual o muy parecida a la de «{rep}», que ya está publicada en YouTube, y YouTube puede sancionar el canal por contenido repetido. Crea esta canción con otra letra.")
        upd(j, pc=8, msg="Comprobando el permiso de YouTube…")
        if y.estado_permiso() != "ok": raise RuntimeError("YouTube no está conectado en este Mac. Pulsa «Conectar YouTube» (en Estado del sistema) y acepta el permiso en el navegador.")
        upd(j, fase="video", pc=20, msg="Creando el vídeo con portada…"); pp = os.path.join(SALIDA, e["portada_yt"]) if e.get("portada_yt") else ""; cp = os.path.join(SALIDA, ((e.get("clip") or {}).get("videos") or {}).get(clip or "", "x")); v = (cp if clip and os.path.isfile(cp) else None) or y.a_video(ruta, {"titulo": e.get("titulo"), "estilo": e.get("estilo"), "portada": pp if os.path.isfile(pp) else ""})
        try:
            upd(j, fase="subiendo", pc=55, msg="Subiendo a YouTube (puede tardar unos minutos)…"); tok = y.token_valido(False)
            tv = titulo_viral(e); upd(j, msg="Título para YouTube: " + tv)
            r = y.subir(v, tv, y.con_credito(descripcion_yt(e)), tok, bool(publico), programar or None)
        finally:
            if v != ruta and os.path.basename(v).endswith("_yt.mp4"):
                try: os.remove(v)
                except OSError: pass
        real = (r.get("status") or {}).get("privacyStatus", "private"); url = f"https://studio.youtube.com/video/{r['id']}/edit"
        reg[h] = {"archivo": os.path.basename(ruta), "id": r["id"], "url": url, "fecha": time.strftime("%Y-%m-%d %H:%M"), "privacidad": real, "programado_para": (r.get("status") or {}).get("publishAt") or ""}; y.guardar_seguro(y.REGISTRO, reg)
        mini_ok, mini_msg = False, "esta canción no tiene portada creada"
        if e.get("portada_yt"):
            upd(j, pc=96, msg="Poniendo la portada como miniatura del vídeo…"); mini_ok, mini_msg = y.miniatura_jpg(r["id"], os.path.join(SALIDA, e["portada_yt"]), tok)
        e["youtube"] = {"url": url, "estado": real, "fecha": time.strftime("%Y-%m-%d"), "miniatura": bool(mini_ok), "programado_para": (r.get("status") or {}).get("publishAt") or ""}; d = [x for x in d if x.get("archivo") != e["archivo"]]; d.insert(0, e); lib_guardar(d)
        marcar_letra_publicada(e.get("titulo"), e.get("letra"), e.get("archivo") or "")   # su letra queda protegida aunque luego borres la canción de la biblioteca
        nota_m = " · Miniatura: tu portada ✔" if mini_ok else (f" · Miniatura NO puesta ({mini_msg})" if e.get("portada_yt") else " · Sin portada: YouTube usará un fotograma como miniatura")
        upd(j, fase="listo", pc=100, ok=True, msg=("Publicada" if real == "public" else "Subida como PRIVADA (revísala y publícala en YouTube Studio)") + nota_m + ": " + url, res=url)
    except BaseException as ex: upd(j, fase="fallo", ok=False, msg=msg_error(ex))
    finally: ACTIVO["yt"] = None


# ---- Cola de subidas programadas (30 canciones, 1 al día…) ----
COLA_F = os.path.join(SALIDA, "cola-youtube.json"); COLA_W = {"t": None}; MAX_SUBIDAS_DIA = 5  # la cuota gratis de YouTube da para unas 5-6 subidas al día
def cola_leer():
    try: return json.load(open(COLA_F, encoding="utf8"))
    except Exception: return []
def cola_guardar(c):
    tmp = COLA_F + ".tmp"; open(tmp, "w", encoding="utf8").write(json.dumps(c, ensure_ascii=False, indent=1)); os.replace(tmp, COLA_F)
def cola_worker():
    fallos = 0
    try:
        while True:
            c = cola_leer(); pend = [x for x in c if x.get("estado") == "pendiente"]
            if not pend: break
            hoy = time.strftime("%Y-%m-%d")
            if sum(1 for x in c if x.get("subida_dia") == hoy) >= MAX_SUBIDAS_DIA: time.sleep(900); continue
            with JLOCK:
                if ACTIVO["yt"]: busy = True
                else: busy = False; j = nuevo_job("youtube"); ACTIVO["yt"] = j["id"]
            if busy: time.sleep(20); continue
            it = pend[0]; prog = it.get("programar")
            try:
                if not prog or datetime.datetime.fromisoformat(prog.replace("Z", "+00:00")) < datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=20):
                    prog = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"); it["programar"] = prog
            except Exception: pass
            trabajo_youtube(j, it["archivo"], False, None, prog)
            c = cola_leer(); it = next((x for x in c if x.get("archivo") == it["archivo"] and x.get("estado") == "pendiente"), None)
            if it is None: continue  # cancelada mientras subía
            if j.get("ok"): it["estado"] = "subida"; it["subida_dia"] = hoy; it["msg"] = j.get("msg", "")[-200:]; fallos = 0
            else:
                m = str(j.get("msg", "")); it["msg"] = m[-300:]
                if "quota" in m.lower() or "cuota" in m.lower(): cola_guardar(c); time.sleep(3600); continue  # sin cuota hoy: reintenta en una hora
                it["estado"] = "error"; fallos += 1
            cola_guardar(c)
            if fallos >= 3: break  # algo va mal (p. ej. YouTube sin conectar): se para y te lo dice
            time.sleep(5)
    finally: COLA_W["t"] = None
def cola_arrancar():
    with JLOCK:
        if COLA_W["t"] and COLA_W["t"].is_alive(): return
        COLA_W["t"] = threading.Thread(target=cola_worker, daemon=True); COLA_W["t"].start()

_EST = {"t": 0, "d": None}
def vivo(url):
    try: ur.urlopen(url, timeout=2); return True
    except Exception as e: return hasattr(e, "code")
def estado():
    if time.time() - _EST["t"] < 8 and _EST["d"]: return _EST["d"]
    try: libre = shutil.disk_usage("/").free / 1e9
    except Exception: libre = -1
    try: yest = yt().estado_permiso() if os.path.exists(os.path.expanduser("~/IslandCrewAI/youtube/client_secret.json")) else "sin_cliente"
    except BaseException: yest = "desconocido"
    ace = vivo(cl.ACE_URL)
    try: rc = recursos(); hace_falta, _ = disco_necesario(ace and modelo_cargado(), rc); presion = rc["presion"]
    except Exception: hace_falta = DISCO_MIN_GB; presion = presion_mac()
    d = {"acestep": ace, "ollama": vivo("http://127.0.0.1:11434/api/tags") or vivo("http://127.0.0.1:11435/api/tags"), "t5": t5_ok(), "salida": SALIDA, "libre_gb": round(libre, 1), "necesita_gb": round(hace_falta, 1), "disco_min_gb": DISCO_MIN_GB, "presion": presion, "youtube": yest, "ffmpeg": bool(shutil.which("ffmpeg"))}
    _EST.update(t=time.time(), d=d); return d
def completar_registro(e):
    """Toda canción tiene su número único: si es antigua y no lo tiene, se le asigna aquí (una sola vez) y se guarda."""
    ruta = os.path.join(SALIDA, e.get("archivo", ""))
    if not os.path.isfile(ruta): return False
    cam = False
    if not e.get("numero"): n, ico, icl = siguiente_numero(); e.update(pieza=n, numero=ico, licencia=icl); cam = True
    if not e.get("duracion_seg"): e["duracion_seg"] = duracion_seg(ruta); cam = True
    if not e.get("sha256"):
        try: e["sha256"] = huella_sha(ruta); cam = True
        except OSError: pass
    return cam
def canciones():
    d = lib_leer(); conocidos = {x.get("archivo") for x in d}; extra = []
    try:
        arch = sorted((f for f in os.listdir(SALIDA) if f.lower().endswith((".mp3", ".wav")) and not f.startswith(".")), key=lambda f: -os.path.getmtime(os.path.join(SALIDA, f)))
        bases = {os.path.splitext(f)[0]: f for f in arch if f.lower().endswith(".mp3")}
        for f in arch:
            b = os.path.splitext(f)[0]
            if f in conocidos or (f.lower().endswith(".wav") and b in bases) or bases.get(b, f) in conocidos: continue
            extra.append({"archivo": f, "titulo": re.sub(r"^\d{8}-\d{6}_", "", b).replace("_", " · "), "estilo": "", "idioma": "", "creada": time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(os.path.join(SALIDA, f)))), "letra": "", "youtube": None})
    except Exception: pass
    todo = d + extra; cam = False
    for e in sorted((x for x in todo if not x.get("numero")), key=lambda x: x.get("creada") or ""):
        cam = completar_registro(e) or cam
    if cam:
        try: lib_guardar([x for x in todo if x.get("numero") or x in d] if False else todo)
        except OSError: pass
    rs = stems_con_respaldo()   # canciones con una versión anterior guardada (botón «Volver a la anterior»); se añade al devolver, no se guarda en la biblioteca
    return [dict(x, respaldo=(os.path.splitext(x.get("archivo", ""))[0] in rs)) for x in todo[:150]]

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _ok_host(self): return (self.headers.get("Host") or "").split(":")[0] in ("127.0.0.1", "localhost")
    def _json(self, d, c=200): b = json.dumps(d, ensure_ascii=False).encode(); self.send_response(c); self.send_header("Content-Type", "application/json; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.send_header("Cache-Control", "no-store"); self.end_headers(); self.wfile.write(b)
    def _fichero(self, ruta, tipo):
        tam = os.path.getsize(ruta); rg = self.headers.get("Range"); a, b = 0, tam - 1; c = 200
        if rg and rg.startswith("bytes="):
            x, _, z = rg[6:].partition("-"); a = int(x) if x else 0; b = int(z) if z else tam - 1; b = min(b, tam - 1); c = 206
        self.send_response(c); self.send_header("Content-Type", tipo); self.send_header("Accept-Ranges", "bytes"); self.send_header("Content-Length", str(b - a + 1))
        if c == 206: self.send_header("Content-Range", f"bytes {a}-{b}/{tam}")
        self.end_headers()
        with open(ruta, "rb") as f:
            f.seek(a); resto = b - a + 1
            while resto > 0:
                bl = f.read(min(1 << 16, resto))
                if not bl: break
                try: self.wfile.write(bl)
                except Exception: break
                resto -= len(bl)
    def do_GET(self):
        if not self._ok_host(): return self._json({"error": "no"}, 403)
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/": b = open(os.path.join(AQUI, "cabra-beats-app.html"), encoding="utf8").read().replace("__TOKEN__", TOKEN).replace("__TIPOS__", TIPOS_JSON).replace("__CLIPOPS__", json.dumps(CLIPOPS, ensure_ascii=False)).replace("__ESTILOS__", json.dumps(grupos_estilos(), ensure_ascii=False), 1).replace("__IDIOMAS__", json.dumps(IDIOMAS, ensure_ascii=False), 1).replace("__ANIMOS__", json.dumps(ANIMOS), 1).replace("__INSTR__", json.dumps(INSTR), 1).replace("__TEMAS__", json.dumps(TEMAS, ensure_ascii=False), 1).encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if u.path in ("/img/cabra-hero.jpg", "/img/cabra-recorte.png"):
            p = os.path.join(AQUI, os.path.basename(u.path))
            if os.path.exists(p): return self._fichero(p, "image/jpeg" if p.endswith(".jpg") else "image/png")
            return self._json({}, 404)
        if u.path == "/logo.png":
            p = os.path.join(AQUI, "cabra-beats-logo.png")
            if not os.path.exists(p): p = os.path.join(RAIZ, "public", "images", "icon-512.png")
            if os.path.exists(p): return self._fichero(p, "image/png")
            return self._json({}, 404)
        if u.path == "/api/ocupado": return self._json({"activo": ocupado(), "pid": os.getpid(), "inicio": int(T_INICIO)})   # sin clave: la ventana de Mac y el latido de la página lo usan
        if u.path == "/avatar":
            b = open(os.path.join(AQUI, "cabra-avatar.html"), encoding="utf8").read().replace("__TOKEN__", TOKEN).encode(); self.send_response(200); self.send_header("Content-Type", "text/html; charset=utf-8"); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b); return
        if u.path.startswith("/av/"):
            rel = u.path[4:].replace("..", ""); p = os.path.join(AQUI, "vendor-avatar", rel)
            MIME = {".mjs": "text/javascript", ".js": "text/javascript", ".wasm": "application/wasm", ".task": "application/octet-stream"}
            if os.path.isfile(p): return self._fichero(p, MIME.get(os.path.splitext(p)[1], "application/octet-stream"))
            return self._json({"error": "falta: ejecuta scripts/preparar-avatar.sh"}, 404)
        if (q.get("t") or [""])[0] != TOKEN and self.headers.get("x-cb") != TOKEN: return self._json({"error": "sin permiso"}, 403)
        if u.path == "/audio":
            f = os.path.basename((q.get("f") or [""])[0]); p = os.path.join(SALIDA, f)
            if f.lower().endswith((".mp3", ".wav")) and os.path.exists(p): return self._fichero(p, "audio/mpeg" if f.lower().endswith(".mp3") else "audio/wav")
            return self._json({}, 404)
        if u.path == "/clip":
            f = (q.get("f") or [""])[0]; pq = os.path.normpath(os.path.join(SALIDA, f))
            if f.startswith("videos/") and pq.startswith(os.path.normpath(SALIDA)) and f.lower().endswith((".mp4", ".jpg")) and os.path.isfile(pq): return self._fichero(pq, "video/mp4" if f.lower().endswith(".mp4") else "image/jpeg")
            return self._json({}, 404)
        if u.path == "/portada":
            f = (q.get("f") or [""])[0].replace("..", ""); pq = os.path.join(SALIDA, f)
            if f.startswith("portadas/") and f.lower().endswith(".jpg") and os.path.isfile(pq): return self._fichero(pq, "image/jpeg")
            return self._json({}, 404)
        if u.path == "/api/estado": return self._json(estado())
        if u.path == "/api/sistema": return self._json(estado_sistema())
        if u.path == "/api/gemini-uso":   # el medidor de peticiones a Gemini (selector de voz de la página)
            try: g = gvoz(); r = g.resumen_uso(); r["texto"] = g.texto_uso(r); return self._json(r)
            except Exception as e: return self._json({"error": str(e)[:160]})
        if u.path == "/api/canciones": return self._json(canciones())
        if u.path == "/api/job": return self._json(JOBS.get((q.get("id") or [""])[0]) or {"fase": "desconocido", "ok": False, "msg": "No encuentro ese trabajo."})
        return self._json({}, 404)
    def do_POST(self):
        if not self._ok_host() or self.headers.get("x-cb") != TOKEN: return self._json({"error": "sin permiso"}, 403)
        try: p = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except Exception: p = {}
        norm_idioma(p)
        r = urlparse(self.path).path
        if r == "/api/azar": return self._json(azar(bool(p.get("letra", True))))
        if r == "/api/ia":
            try:
                if p.get("campo") == "letra":
                    idea = p.get("letra") if es_borrador(p.get("letra")) else ""; tema = ((idea or "") + " " + (p.get("tema") or "")).strip(); tit = (p.get("titulo") or "").strip(); est = nombres_estilos(p.get("estilo") or "pop")
                    if not tit and idea: tit = ia_titulo_de(idea, est, p.get("idioma") or "es")
                    return self._json({"texto": letra_unica(tit or "Sin título", p.get("estilo") or "pop", p.get("idioma") or "es", tema, int(p.get("duracion") or 120), None, {"ids": lista_estilos(p), "acento": p.get("acento")}), "titulo": tit})
                est = nombres_estilos(p.get("estilo") or "pop")
                if p.get("campo") == "artista": return self._json({"texto": ia_artista(est, p.get("idioma") or "es")})
                t, tm = ia_titulo_tema(est, p.get("idioma") or "es"); return self._json({"texto": t if p.get("campo") == "titulo" else tm})
            except BaseException as e: return self._json({"error": msg_error(e)}, 500)
        if r == "/api/jingle-letra":
            try:
                l = letra_jingle(p); tit = "Jingle · " + (p.get("negocio") or "").strip(); esl = (p.get("eslogan") or "").strip()
                if not esl:
                    try: esl = ollama_gen(f"Escribe UN eslogan publicitario de máximo 7 palabras para «{p.get('negocio')}» ({p.get('tipo')}), sin inventar datos ni precios. Responde SOLO con el eslogan.", 0.9).strip().split("\n")[0].strip(" \"«»'*.")
                    except BaseException: esl = ""
                return self._json({"letra": l, "titulo": tit, "eslogan": esl})
            except BaseException as e: return self._json({"error": msg_error(e)}, 500)
        if r == "/api/clip-universo":
            arch = os.path.basename(p.get("archivo") or ""); d = lib_leer(); e = lib_ent(d, arch)
            if e is None: return self._json({"error": "no encuentro la canción"}, 404)
            u = clip_universo(e, bool(p.get("nuevo")), p.get("forzar")); st = os.path.splitext(arch)[0]; mu = os.path.join("videos", st, f"muestra-{int(time.time())}.jpg")
            try:
                esc = os.path.join(SALIDA, "videos", st, "escenas"); fo = next((os.path.join(esc, f) for f in sorted(os.listdir(esc)) if f.endswith("-h.jpg")), None) if os.path.isdir(esc) else None
                if not fo and e.get("portada"): fo = os.path.join(SALIDA, e["portada"].replace("portada-3000-con-texto", "portada-3000-sin-texto"))
                for f0 in glob.glob(os.path.join(SALIDA, "videos", st, "muestra-*.jpg")): os.remove(f0)
                vc.muestra(e, u, os.path.join(SALIDA, mu), fo)
            except BaseException as ex: mu = ""
            e["clip"]["muestra"] = mu; lib_guardar(d); return self._json({"ok": True, "universo": u, "muestra": mu})
        if r == "/api/clip":
            with JLOCK:
                if ACTIVO["video"]: return self._json({"id": ACTIVO["video"], "ya": True})
                j = nuevo_job("video"); ACTIVO["video"] = j["id"]
            threading.Thread(target=trabajo_clip, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/crear":
            with JLOCK:
                if ACTIVO["crear"]: return self._json({"id": ACTIVO["crear"], "ya": True})
                j = nuevo_job("crear"); ACTIVO["crear"] = j["id"]
            threading.Thread(target=trabajo_crear, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/sistema-accion":   # reinicios y comprobaciones REALES (cada uno mide el antes y el después); ver trabajo_sistema
            with JLOCK:
                if ACTIVO["sistema"]: return self._json({"id": ACTIVO["sistema"], "ya": True})
                j = nuevo_job("sistema"); ACTIVO["sistema"] = j["id"]
            threading.Thread(target=trabajo_sistema, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/mejorar":   # modo: remasterizar · deshacer · rehacer (toma nueva que solo sustituye a la original si mide mejor)
            if p.get("modo") == "rehacer":
                arch = os.path.basename(p.get("archivo") or ""); e = lib_ent(lib_leer(), arch)
                if e is None: return self._json({"error": "No encuentro esa canción en la biblioteca."}, 404)
                with JLOCK:
                    if ACTIVO["crear"]: return self._json({"error": "Ya se está creando una canción: espera a que termine."}, 409)
                    j = nuevo_job("crear"); ACTIVO["crear"] = j["id"]
                q = p_de_entrada(e); q["_rehacer"] = {"archivo": arch}
                threading.Thread(target=trabajo_crear, args=(j, q), daemon=True).start(); return self._json({"id": j["id"]})
            with JLOCK:
                if ACTIVO["mejorar"]: return self._json({"id": ACTIVO["mejorar"], "ya": True})
                j = nuevo_job("mejorar"); ACTIVO["mejorar"] = j["id"]
            threading.Thread(target=trabajo_mejorar, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/youtube":
            with JLOCK:
                if ACTIVO["yt"]: return self._json({"id": ACTIVO["yt"], "ya": True})
                j = nuevo_job("youtube"); ACTIVO["yt"] = j["id"]
            threading.Thread(target=trabajo_youtube, args=(j, p.get("archivo") or "", p.get("publico"), p.get("clip"), p.get("programar")), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/conectar-youtube":
            def con():
                try: yt().token_valido(True, True)
                except BaseException: pass
                _EST["t"] = 0
            threading.Thread(target=con, daemon=True).start(); return self._json({"ok": True, "msg": "Se abre el navegador para que aceptes el permiso de YouTube."})
        if r == "/api/avatar-informe":
            f = os.path.join(SALIDA, "avatar-informe.json")
            try: d = json.load(open(f, encoding="utf8"))
            except Exception: d = []
            d.append(p); json.dump(d[-30:], open(f, "w", encoding="utf8"), ensure_ascii=False, indent=1)
            return self._json({"ok": True})
        if r == "/api/ajustes":
            d = ajustes_leer()
            for k in ("poeta", "actualidad", "poeta_nube"):
                if k in p: d[k] = bool(p[k])
            if p: json.dump(d, open(AJUSTES_F, "w", encoding="utf8"))
            return self._json(d)
        if r == "/api/limpiar":
            return self._json(limpiar_temporales(300))
        if r == "/api/plan":
            f = os.path.join(SALIDA, "plan-crecimiento.json")
            try: d = json.load(open(f, encoding="utf8"))
            except Exception: d = {}
            if p.get("guardar"):
                nuevo = {k: p["guardar"].get(k) for k in ("inicio", "fase", "subs", "horas", "shorts", "avisos", "vistas") if k in p["guardar"]}
                h = d.get("historial") or []
                if any(k in nuevo for k in ("subs", "horas", "vistas")): h.append({"fecha": time.strftime("%Y-%m-%d"), "subs": nuevo.get("subs", d.get("subs")), "horas": nuevo.get("horas", d.get("horas")), "vistas": nuevo.get("vistas", d.get("vistas"))})
                d.update(nuevo); d["historial"] = h[-60:]; json.dump(d, open(f, "w", encoding="utf8"), ensure_ascii=False, indent=1)
            return self._json(d)
        if r == "/api/yt-lote":
            c = cola_leer(); hay = {x["archivo"] for x in c if x.get("estado") in ("pendiente", "subida")}; lib = {x.get("archivo"): x for x in lib_leer()}; n = 0
            for it in p.get("items") or []:
                a = os.path.basename(it.get("archivo") or "")
                if a in hay or not os.path.exists(os.path.join(SALIDA, a)) or (lib.get(a) or {}).get("youtube"): continue
                c.append({"archivo": a, "titulo": (lib.get(a) or {}).get("titulo") or a, "programar": it.get("programar"), "estado": "pendiente"}); hay.add(a); n += 1
            cola_guardar(c)
            if n: cola_arrancar()
            return self._json({"ok": True, "añadidas": n})
        if r == "/api/yt-cola":
            c = cola_leer(); return self._json({"cola": c, "activa": bool(COLA_W["t"] and COLA_W["t"].is_alive()), "max_dia": MAX_SUBIDAS_DIA})
        if r == "/api/yt-cola-cancelar":
            c = cola_leer()
            for x in c:
                if x.get("estado") in ("pendiente", "error"): x["estado"] = "cancelada"
            cola_guardar(c); return self._json({"ok": True})
        if r == "/api/yt-cola-reintentar":
            c = cola_leer()
            for x in c:
                if x.get("estado") == "error": x["estado"] = "pendiente"
            cola_guardar(c); cola_arrancar(); return self._json({"ok": True})
        if r == "/api/borrar":
            n = 0; fs = p.get("archivos") or []
            if p.get("subidas"): fs = [x["archivo"] for x in lib_leer() if x.get("youtube")]
            for f in fs:
                st = os.path.splitext(os.path.basename(f))[0]
                for suf in (".mp3", ".wav", "-ficha.txt"):
                    q = os.path.join(SALIDA, st + suf)
                    if os.path.isfile(q):
                        try: os.remove(q); n += 1
                        except OSError: pass
            for f in fs:
                for sub in ("portadas", "videos"): shutil.rmtree(os.path.join(SALIDA, sub, os.path.splitext(os.path.basename(f))[0]), ignore_errors=True)
                for q in glob.glob(os.path.join(glob.escape(ORIG_DIR), glob.escape(os.path.splitext(os.path.basename(f))[0]) + ".*")):   # también sus copias de versiones anteriores
                    try: os.remove(q)
                    except OSError: pass
            quitar = {os.path.splitext(os.path.basename(f))[0] for f in fs}
            lib_guardar([x for x in lib_leer() if os.path.splitext(x.get("archivo", ""))[0] not in quitar]); _EST["t"] = 0
            return self._json({"ok": True, "borrados": n})
        if r == "/api/portada":
            with JLOCK:
                if ACTIVO["portada"]: return self._json({"id": ACTIVO["portada"], "ya": True})
                j = nuevo_job("portada"); ACTIVO["portada"] = j["id"]
            threading.Thread(target=trabajo_portada, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/voz-estado": return self._json(voz_estado())
        if r == "/api/voz-subir":
            import base64; nom = nombre_voz(p.get("nombre")); carp = os.path.join(SALIDA, "voces", nom, "audios"); os.makedirs(carp, exist_ok=True); n = 0
            for a in p.get("archivos") or []:
                nm = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(a.get("nombre") or f"audio{n}.wav"))[-60:]
                open(os.path.join(carp, f"{n:03d}_{nm}"), "wb").write(base64.b64decode((a.get("b64") or "").split(",", 1)[-1])); n += 1
            return self._json({"ok": True, "subidos": n, "total": len(os.listdir(carp))})
        if r == "/api/voz":
            with JLOCK:
                if ACTIVO["voz"]: return self._json({"id": ACTIVO["voz"], "ya": True})
                j = nuevo_job("voz"); ACTIVO["voz"] = j["id"]
            threading.Thread(target=trabajo_voz, args=(j, p), daemon=True).start(); return self._json({"id": j["id"]})
        if r == "/api/portada-estado":
            arch = os.path.basename(p.get("archivo") or ""); d = lib_leer(); e = next((x for x in d if x.get("archivo") == arch), None)
            if e is None: return self._json({"error": "no encuentro la canción"}, 404)
            st = os.path.splitext(arch)[0]; ts = str(p.get("ts") if p.get("ts") is not None else e.get("portada_sel", ""))
            if e.get("portada") and not e.get("portadas"): e["portadas"] = [{"ts": "", "ok": bool(e.get("portada_ok"))}]
            lst = e.get("portadas", [])
            if p.get("estado") == "aprobar":
                for x in lst: x["ok"] = (x["ts"] == ts)
                poner_portada(e, st, ts)
            elif p.get("estado") == "usar": poner_portada(e, st, ts)
            elif p.get("estado") == "eliminar":
                shutil.rmtree(os.path.join(SALIDA, "portadas", st, ts) if ts else os.path.join(SALIDA, "portadas", st), ignore_errors=True)
                lst = [x for x in lst if x["ts"] != ts]; e["portadas"] = lst
                if lst: poner_portada(e, st, lst[-1]["ts"])
                else:
                    for k in ("portada", "portada_yt", "portada_ok", "portada_v", "portada_sel", "portadas"): e.pop(k, None)
            lib_guardar(d); return self._json({"ok": True})
        if r == "/api/meta":
            arch = os.path.basename(p.get("archivo") or ""); d = lib_leer(); e = next((x for x in d if x.get("archivo") == arch), None)
            if e is None: e = {"archivo": arch, "titulo": os.path.splitext(arch)[0]}; d.insert(0, e)
            for k in ("titulo", "artista"):
                if p.get(k) is not None: e[k] = str(p[k]).strip()[:120]
            lib_guardar(d); return self._json({"ok": True})
        if r == "/api/finder":
            f = os.path.basename(p.get("archivo") or ""); c = p.get("portada"); subprocess.Popen(["open", os.path.join(SALIDA, "videos" if p.get("clip") else "portadas", os.path.splitext(f)[0])] if (c or p.get("clip")) else ["open", "-R", os.path.join(SALIDA, f)]); return self._json({"ok": True})
        if r == "/api/salir": marcar_salida(); self._json({"ok": True}); threading.Thread(target=lambda: (time.sleep(0.4), os._exit(0)), daemon=True).start(); return
        return self._json({}, 404)

def puerto_libre():
    for pt in [8765] + list(range(8766, 8790)):
        s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # tras un reinicio el puerto sigue en TIME_WAIT: sin esto elegiría otro y la ventana abierta se quedaría sin programa
        try: s.bind(("127.0.0.1", pt)); s.close(); return pt
        except OSError: s.close()
    return 0
def abrir_ventana(url):
    if os.environ.get("CB_NO_VENTANA"): return
    _nat = os.path.expanduser("~/Library/Application Support/IslandCrewSuite/programa/app/bin/ventana-mac"); _ico = os.path.expanduser("~/Library/Application Support/IslandCrewSuite/programa/app/musica.icns")
    if os.path.isfile(_nat):  # ventana propia de Mac (sin Chrome), igual que los otros tres programas
        subprocess.Popen([_nat, "--url", url, "Cabra Beats Island Crew", _ico], start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); return
    if os.environ.get("CB_NO_VENTANA"): return
    chrome = "/Applications/Google Chrome.app"
    if os.path.isdir(chrome): subprocess.Popen(["open", "-na", "Google Chrome", "--args", "--app=" + url, "--user-data-dir=" + os.path.expanduser("~/IslandCrewAI/ventana-chrome"), "--window-size=1180,860"])
    else: subprocess.Popen(["open", url])
def main():
    os.makedirs(os.path.dirname(INFO), exist_ok=True)
    if "--limpiar" in sys.argv:
        r = limpiar_temporales(0, True); print(f"Limpieza hecha: {r['archivos']} elementos, {r['liberado_mb']} MB liberados."); return
    if "--parar" in sys.argv:
        marcar_salida()
        try: i = json.load(open(INFO)); os.kill(int(i["pid"]), 15); print("Cabra Beats parado.")
        except Exception: print("No estaba en marcha.")
        return
    try:  # si ya está en marcha, solo se vuelve a abrir la ventana
        i = json.load(open(INFO)); os.kill(int(i["pid"]), 0)
        if vivo(f"http://127.0.0.1:{i['port']}/logo.png"):
            print(f"{time.strftime('%F %T')} Ya hay un Cabra Beats en marcha (pid {i['pid']}, puerto {i['port']}): no arranco otro. {'Sin ventana propia.' if os.environ.get('CB_NO_VENTANA') else 'Abro su ventana.'}", flush=True)
            abrir_ventana(f"http://127.0.0.1:{i['port']}/"); return
    except Exception: pass
    pt = int(os.environ.get("CB_PUERTO") or puerto_libre()); srv = ThreadingHTTPServer(("127.0.0.1", pt), H)
    json.dump({"pid": os.getpid(), "port": pt}, open(INFO, "w")); os.chmod(INFO, 0o600)
    try: os.remove(MARCA_SALIDA)   # ya está en marcha otra vez: vale que el vigilante la vigile
    except OSError: pass
    threading.Timer(0.8, lambda: abrir_ventana(f"http://127.0.0.1:{pt}/")).start()
    def calentar():  # despierta solo la IA de letras. El motor de música NO se enciende aquí: carga ~9 GB y solo debe estar encendido mientras compones (se enciende solo al crear y se apaga a los pocos minutos)
        try: modelo()
        except BaseException: pass
        _EST["t"] = 0
    threading.Thread(target=calentar, daemon=True).start()
    threading.Thread(target=vigilar_motor, daemon=True).start()
    threading.Thread(target=_vigilante_al_arrancar, daemon=True).start()   # deja instalado y al día el vigilante (cada vez que se abre el programa)
    threading.Thread(target=lambda: (time.sleep(5), limpiar_temporales(1200)), daemon=True).start()
    if any(x.get("estado") == "pendiente" for x in cola_leer()): cola_arrancar()
    print(f"{time.strftime('%F %T')} Cabra Beats personal en marcha (puerto {pt}, pid {os.getpid()}, {'sin' if os.environ.get('CB_NO_VENTANA') else 'con'} ventana propia).", flush=True); srv.serve_forever()
if __name__ == "__main__": main()

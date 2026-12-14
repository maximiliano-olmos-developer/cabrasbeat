#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""VIGILANTE de Island Crew · cada 2 minutos comprueba que todo lo de la música y la IA funciona y lo arregla solo.
  · Puerta IA (Ollama compartido): si no responde 2 veces seguidas, la reinicia.
  · Cabra Beats: si está abierta pero colgada (no responde 2 veces seguidas) la cierra y la VUELVE A ABRIR sola en el mismo puerto (la ventana se reconecta).
    Si se ha caído con la ventana todavía abierta, también la vuelve a encender. Nunca la toca mientras está creando o respondiendo.
    Si la cierras tú (botón «Salir» o cerrando la ventana) no la reabre. Máximo 3 reaperturas por hora (si se cae más, avisa).
  · Motor de música (ACE-Step): si está colgado (vivo pero sin responder 3 veces) lo reinicia. Si está apagado no pasa nada: se enciende al crear.
    Si nadie lo usa (sin Cabra Beats y sin trabajo en el motor) lo apaga: gasta unos 10 GB de memoria.
  · RED DE SEGURIDAD DEL MAC: con la memoria en estado crítico 2 comprobaciones seguidas, o con menos de 2 GB de disco interno libre, apaga el motor de música YA
    (el 13-dic el motor cargado + el disco casi lleno bloquearon el Mac durante casi una hora).
  · Pillow: comprueba que la librería de las portadas carga en el Python de Cabra Beats.
  · Disco T5 y espacio del disco interno: si algo falla y no se puede arreglar solo, avisa con una notificación del Mac.
Registro: ~/IslandCrewAI/puerta-ia/vigilante.log   ·   Uso manual: python3 vigilante.py  (hace una comprobación y la muestra)
Solo usa la librería estándar de Python (3.9 o más nuevo).
Pruebas: VIGILANTE_SECO=1 (no toca nada, solo cuenta lo que haría) · VIG_DIR · VIG_INFO · VIG_SALIDA · VIG_PRES · VIG_LIB · VIG_VENTANA · VIG_PROCVENT · VIG_SERV_PAT · VIG_MOTOR
         VIG_LOGAPP · VIG_LOGACE · VIG_APPCB · VIG_OLLAMA · VIG_ACE · VIG_T5 · VIG_ESPERA · VIG_PYTHONS · VIG_PIP
"""
import os
import re
import sys
import json
import time
import shutil
import signal
import subprocess
import urllib.error
import urllib.request

HOME = os.path.expanduser("~")
UID = os.getuid()
# Se rellenan en configurar() al empezar (las pruebas los cambian con variables de entorno)
SECO = False
BASE = LOG = EST = INFO = SALIO = SERV = LOGAPP = LOGACE = VENT = PROCV = APPCB = OLLAMA = ACE = T5 = PIP = ""
MOTOR = MOTOR_AMPLIO = ""      # lo que identifica al motor de música ACE-Step en la lista de procesos
ESPERA = 3.0
PYS = []


def configurar():
    global SECO, BASE, LOG, EST, INFO, SALIO, SERV, LOGAPP, LOGACE, VENT, PROCV, APPCB, OLLAMA, ACE, T5, PIP, ESPERA, PYS, MOTOR, MOTOR_AMPLIO
    e = os.environ.get
    ia = os.path.join(HOME, "IslandCrewAI")
    SECO = bool(e("VIGILANTE_SECO"))
    MOTOR = e("VIG_MOTOR") or "acestep-api|start_api_server_macos"
    MOTOR_AMPLIO = e("VIG_MOTOR") or "acestep|start_api_server_macos"
    BASE = e("VIG_DIR") or os.path.join(ia, "puerta-ia")
    LOG = os.path.join(BASE, "vigilante.log")
    EST = os.path.join(BASE, ".vigilante")
    INFO = e("VIG_INFO") or os.path.join(ia, "cabra-beats-app.json")
    SALIO = e("VIG_SALIDA") or os.path.join(ia, ".cabra-salida-voluntaria")
    SERV = e("VIG_SERV_PAT") or "scripts/cabra-beats-app.py"
    LOGAPP = e("VIG_LOGAPP") or os.path.join(ia, "cabra-beats-app.log")
    LOGACE = e("VIG_LOGACE") or os.path.join(ia, "acestep.log")
    VENT = e("VIG_VENTANA") or "ventana-mac --url http://127.0.0.1:[0-9]+/ Cabra Beats"
    PROCV = e("VIG_PROCVENT") or "CabraBeats"
    # Se reabre con la MISMA aplicación del Dock (open): un trabajo de launchd no puede leer Descargas ni Escritorio (macOS lo bloquea: «Operation not permitted»),
    # pero la aplicación abierta por LaunchServices tiene los mismos permisos que cuando haces clic en el Dock. Además así el programa nuevo no depende de este script.
    APPCB = e("VIG_APPCB") or os.path.join(HOME, "Applications", "Cabra Beats Island Crew.app")
    OLLAMA = e("VIG_OLLAMA") or "http://127.0.0.1:11434"
    ACE = e("VIG_ACE") or "http://127.0.0.1:8001"
    T5 = e("VIG_T5") or "/Volumes/T5 EVO/IslandCrewAI"
    PIP = e("VIG_PIP") or "/opt/homebrew/bin/python3"
    try:
        ESPERA = float(e("VIG_ESPERA") or 3)
    except ValueError:
        ESPERA = 3.0
    PYS = [x for x in (e("VIG_PYTHONS") or ":".join([os.path.join(ia, "ACE-Step-1.5", ".venv", "bin", "python3"),
                                                       "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
                                                       "/opt/homebrew/bin/python3"])).split(":") if x]
    # launchd arranca con un PATH mínimo: se asegura de que estén los comandos del sistema (open, osascript, launchctl, sysctl)
    p = os.environ.get("PATH", "")
    for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin"):
        if d not in p.split(":"):
            p = (p + ":" if p else "") + d
    os.environ["PATH"] = p


# ───────────────────────── utilidades ─────────────────────────
def ahora():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def muestra(txt):
    try:
        print(txt, flush=True)
    except Exception:
        pass


def apunta(msg):
    """Lo escribe en pantalla y en el registro (en modo seco, solo en pantalla)."""
    linea = "%s %s" % (ahora(), msg)
    muestra(linea)
    if SECO:
        return
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(linea + "\n")
    except OSError:
        pass


def reciente(ruta, seg):
    """True si ese archivo se ha escrito hace menos de `seg` segundos (el programa está trabajando)."""
    try:
        return time.time() - os.stat(ruta).st_mtime < seg
    except OSError:
        return False


def leer(ruta):
    """Texto de un archivo, o None si no se puede leer."""
    try:
        with open(ruta, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def apunta_cada(clave, msg, seg=3600):
    """Para problemas que duran horas (disco lleno...): se anota la primera vez y luego como mucho una vez por hora, para no llenar el registro."""
    k = os.path.join(EST, "log-" + clave)
    if reciente(k, seg):
        muestra("%s %s" % (ahora(), msg))
        return
    if not SECO:
        try:
            open(k, "a").close()
            os.utime(k, None)
        except OSError:
            pass
    apunta(msg)


def ejecutar(cmd, timeout=30):
    """Ejecuta un comando y devuelve (código, salida). Nunca lanza una excepción."""
    try:
        r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout, universal_newlines=True)
        return r.returncode, r.stdout or ""
    except Exception as e:
        return 127, str(e)


def lanza(desc, cmd, timeout=30):
    """Hace la acción de verdad; en modo seco solo dice que la haría. Devuelve el código de salida."""
    if SECO:
        muestra("SECO: " + desc)
        return 0
    return ejecutar(cmd, timeout)[0]


def avisa(clave, texto):
    """Notificación del Mac, como mucho una por hora y por motivo."""
    k = os.path.join(EST, "aviso-" + clave)
    if reciente(k, 3600):
        return
    if SECO:
        muestra("SECO: aviso «%s»" % texto)
        return
    try:
        os.makedirs(EST, exist_ok=True)
        open(k, "a").close()
        os.utime(k, None)
    except OSError:
        pass
    t = texto.replace("\\", "\\\\").replace('"', '\\"')
    ejecutar(["osascript", "-e", 'display notification "%s" with title "Island Crew · Vigilante"' % t], 15)


def fallos(nombre, op):
    """Contador de comprobaciones fallidas seguidas: op '+' suma 1, '-' lo pone a 0. Devuelve el valor."""
    f = os.path.join(EST, "fallo-" + nombre)
    try:
        n = int((leer(f) or "0").strip() or 0)
    except ValueError:
        n = 0
    if op == "+":
        n += 1
        if not SECO:
            try:
                os.makedirs(EST, exist_ok=True)
                with open(f, "w") as fh:
                    fh.write("%d\n" % n)
            except OSError:
                pass
        return n
    if not SECO:
        try:
            os.remove(f)
        except OSError:
            pass
    return 0


class _SinRedireccion(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_ABRE = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SinRedireccion())


def http(url, t=8):
    """(código HTTP, cuerpo) o (0, '') si no hay respuesta."""
    try:
        with _ABRE.open(url, timeout=t) as r:
            return r.getcode(), r.read(65536).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read(65536).decode("utf-8", "replace")
        except Exception:
            return e.code, ""
    except Exception:
        return 0, ""


def vivo(url, t=8):
    """El servidor contesta (200, o 404 si solo tiene otras rutas)."""
    return http(url, t)[0] in (200, 404)


def pid_vivo(pid):
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _ps(columna):
    rc, out = ejecutar(["ps", "-axww", "-o", "pid=," + columna + "="], 20)
    d = {}
    for l in out.splitlines():
        p = l.strip().split(None, 1)
        if len(p) == 2 and p[0].isdigit():
            d[int(p[0])] = p[1]
    return d


def procesos():
    """[(pid, nombre del ejecutable, línea de comandos)] de todos los procesos menos este."""
    cm = _ps("command")
    nm = _ps("comm")
    yo = os.getpid()
    return [(pid, os.path.basename(nm.get(pid, "")), c) for pid, c in cm.items() if pid != yo]


def hay_procesos(patron):
    """Como «pgrep -f»: algún proceso tiene en su línea de comandos algo que encaja con el patrón."""
    rx = re.compile(patron)
    return any(rx.search(c) for _pid, _n, c in procesos())


def matar(patron, fuerza=False):
    """Como «pkill -f» (o «pkill -9 -f» con fuerza): envía la señal a los procesos que encajan con el patrón. Devuelve cuántos."""
    rx = re.compile(patron)
    sig = signal.SIGKILL if fuerza else signal.SIGTERM
    n = 0
    for pid, _nombre, cmd in procesos():
        if not rx.search(cmd):
            continue
        if SECO:
            muestra("SECO: pararía el proceso %d (%s)" % (pid, cmd[:70]))
            n += 1
            continue
        try:
            os.kill(pid, sig)
            n += 1
        except OSError:
            pass
    return n


def apagar_motor(fuerza=False):
    for patron in MOTOR.split("|"):
        matar(patron, fuerza)


def motor_procesos():
    return hay_procesos(MOTOR)


def motor_con_tareas():
    """True si el motor tiene alguna tarea corriendo o en cola."""
    return bool(re.search(r'"(running|queued)": *[1-9]', http(ACE + "/v1/stats", 5)[1]))


def hay_ventana():
    if any(n == PROCV for _p, n, _c in procesos()):
        return True
    return hay_procesos(VENT)


def leer_info(ruta):
    """(pid, puerto) del archivo {"pid": N, "port": N} que escribe Cabra Beats al arrancar; (None, None) si no se puede leer."""
    t = leer(ruta)
    if t is None:
        return None, None
    try:
        d = json.loads(t)
        return int(d["pid"]), int(d["port"])
    except Exception:
        pid = re.search(r'"pid": *([0-9]+)', t)
        pt = re.search(r'"port": *([0-9]+)', t)
        return (int(pid.group(1)) if pid else None), (int(pt.group(1)) if pt else None)


def disco_libre():
    """(GB libres del disco interno como número, como texto con un decimal)."""
    v = os.environ.get("VIG_LIB")
    if v:
        try:
            return float(v), v
        except ValueError:
            pass
    gb = round(shutil.disk_usage("/").free / 1073741824.0, 1)
    return gb, "%.1f" % gb


def presion():
    v = os.environ.get("VIG_PRES")
    if v:
        return v
    rc, out = ejecutar(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"], 10)
    return out.strip() if rc == 0 and out.strip() else "1"


# ───────────────────────── 1) Puerta IA ─────────────────────────
def comprobar_puerta_ia():
    if vivo(OLLAMA + "/api/version", 5):
        fallos("ollama", "-")
        muestra("OK  Puerta IA (Ollama)")
        return
    n = fallos("ollama", "+")
    apunta("Puerta IA no responde (%d)" % n)
    if n >= 2:
        lanza("launchctl kickstart -k es.islandcrew.puerta-ia", ["launchctl", "kickstart", "-k", "gui/%d/es.islandcrew.puerta-ia" % UID])
        apunta("Puerta IA reiniciada")
        fallos("ollama", "-")


# ───────────────────────── 2) Cabra Beats ─────────────────────────
def relanzar_cabra(puerto):
    """Vuelve a abrir Cabra Beats con la aplicación del Dock. Con el MISMO puerto en el que estaba, la ventana abierta se reconecta sola
    (la página detecta el reinicio y se recarga). Máximo 3 veces por hora."""
    reg = os.path.join(EST, "relanzadas")
    t = int(time.time())
    previas = [int(x) for x in (leer(reg) or "").split() if x.isdigit()]
    if sum(1 for x in previas if x > t - 3600) >= 3:
        apunta("Cabra Beats se ha caído 3 veces en la última hora: no la reabro más. Ábrela tú desde el Dock y mira ~/IslandCrewAI/cabra-beats-app.log")
        avisa("relanzar", "Cabra Beats se cae una y otra vez. Ábrela tú desde el Dock.")
        return False
    if not os.path.isdir(APPCB):
        apunta("No encuentro «%s»: no puedo reabrir Cabra Beats. Ábrela tú desde el Dock." % APPCB)
        avisa("relanzar", "Cabra Beats se ha cerrado y no puedo reabrirla sola. Ábrela tú desde el Dock.")
        return False
    if SECO:
        muestra("SECO: reabriría Cabra Beats en el puerto %s" % (puerto or "libre"))
        return True
    try:
        os.makedirs(EST, exist_ok=True)
        with open(reg, "a") as f:
            f.write("%d\n" % t)
    except OSError:
        pass
    # -g: sin pasar al primer plano · -n: instancia nueva aunque quede algo de la anterior · CB_NO_VENTANA: la ventana que ya estaba abierta se reconecta, no se abre otra
    cmd = ["open", "-g", "-n", "--env", "CB_NO_VENTANA=1"] + (["--env", "CB_PUERTO=%s" % puerto] if puerto else []) + [APPCB]
    if ejecutar(cmd, 30)[0] != 0:
        apunta("No he podido reabrir Cabra Beats (open falló). Ábrela tú desde el Dock.")
        avisa("relanzar", "No he podido reabrir Cabra Beats. Ábrela tú desde el Dock.")
        return False
    apunta("Cabra Beats reabierta sola (puerto %s)" % (puerto or "nuevo"))
    return True


def cerrar_programa(pid):
    if SECO:
        muestra("SECO: cerraría el proceso %d" % pid)
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    time.sleep(ESPERA)
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def comprobar_cabra_beats():
    if not os.path.isfile(INFO):
        return
    pid, pt = leer_info(INFO)
    if pid and pid_vivo(pid):
        fallos("cabrafuera", "-")
        if vivo("http://127.0.0.1:%s/" % pt, 20):
            fallos("cabra", "-")
            muestra("OK  Cabra Beats (abierta)")
            return
        n = fallos("cabra", "+")
        apunta("Cabra Beats no responde (%d)" % n)
        if n >= 2 and not reciente(LOGAPP, 300):   # si ha escrito en su registro hace poco, está trabajando: no se toca
            cerrar_programa(pid)
            fallos("cabra", "-")
            if hay_ventana():
                apunta("Cabra Beats estaba colgada: cerrada.")
                relanzar_cabra(pt)
            else:
                apunta("Cabra Beats estaba colgada: cerrada. Ábrela desde el Dock.")
                avisa("cabra", "Cabra Beats se había colgado y la he cerrado. Ábrela otra vez desde el Dock.")
        return
    # El programa ya no está. Si la ventana sigue abierta y no lo cerraste tú, se ha caído: se vuelve a encender (tras 2 comprobaciones seguidas, para no pisar un cierre normal).
    if os.path.isfile(SALIO):
        fallos("cabrafuera", "-")
        muestra("--  Cabra Beats cerrada por ti (no se reabre)")
    elif hay_ventana() and not hay_procesos(SERV):
        n = fallos("cabrafuera", "+")
        apunta("Cabra Beats se ha caído con la ventana abierta (%d)" % n)
        if n >= 2:
            fallos("cabrafuera", "-")
            relanzar_cabra(pt)
    else:
        fallos("cabrafuera", "-")
        muestra("--  Cabra Beats cerrada (normal)")


# ───────────────────────── 3) Motor de música ─────────────────────────
def comprobar_motor():
    if not (motor_procesos() or hay_procesos(MOTOR_AMPLIO)):
        muestra("--  Motor de música apagado (se enciende al crear)")
        fallos("huerfano", "-")
        return
    if vivo(ACE + "/health", 30):
        fallos("ace", "-")
        muestra("OK  Motor de música (ACE-Step)")
    else:
        n = fallos("ace", "+")
        apunta("Motor de música no responde (%d)" % n)
        if n >= 3 and not reciente(LOGACE, 600) and not reciente(LOGAPP, 600):
            apagar_motor()
            apunta("Motor de música colgado: reiniciado (se vuelve a encender al crear)")
            fallos("ace", "-")
    # Motor sin dueño: si no hay programa de Cabra Beats y el motor no tiene ninguna tarea, se apaga (carga ~10 GB de memoria y nadie lo usa)
    if motor_procesos() and not hay_procesos(SERV) and not motor_con_tareas():
        n = fallos("huerfano", "+")
        muestra("--  Motor de música encendido sin Cabra Beats ni tareas (%d)" % n)
        if n >= 2:
            apagar_motor()
            apunta("Motor de música apagado: nadie lo estaba usando (liberados ~10 GB de memoria)")
            fallos("huerfano", "-")
    else:
        fallos("huerfano", "-")


# ───────────────────────── 4) Pillow ─────────────────────────
def comprobar_pillow():
    """Pillow (las portadas) tiene que cargar en algún Python que pueda usar Cabra Beats."""
    for c in PYS:
        if os.access(c, os.X_OK) and ejecutar(["/usr/bin/arch", "-arm64", c, "-c", "from PIL import Image"], 60)[0] == 0:
            muestra("OK  Pillow (portadas)")
            return
    apunta_cada("pillow", "Ningún Python tiene Pillow")
    if lanza("instalar Pillow", [PIP, "-m", "pip", "install", "--user", "--break-system-packages", "-q", "Pillow"], 300) == 0 and not SECO:
        apunta("Pillow reinstalada")


# ───────────────────────── 5) Discos ─────────────────────────
def comprobar_discos():
    if os.path.isdir(T5):
        muestra("OK  Disco T5 EVO")
    else:
        apunta_cada("t5", "Falta el disco T5 EVO")
        avisa("t5", "El disco T5 EVO no está conectado: sin él no hay música ni IA de letras.")
    gb, txt = disco_libre()
    if gb < 5:
        apunta_cada("disco", "Disco interno con %s GB libres" % txt)
        if gb >= 2:   # por debajo de 2 GB avisa la red de seguridad (con un mensaje más concreto): no se duplica la notificación
            avisa("disco", "Al Mac le quedan %s GB libres. Para crear música necesita unos 10 GB: reinicia el Mac o libera espacio." % txt)
    else:
        muestra("OK  Disco interno: %s GB libres" % txt)


# ───────────────────────── 6) Red de seguridad ─────────────────────────
def red_de_seguridad():
    """Sin memoria (2 comprobaciones seguidas) o con menos de 2 GB de disco, el motor de música se apaga YA (es lo que atascó el Mac el 13-dic)."""
    pres = presion()
    if pres == "4":
        np_ = fallos("presion", "+")
    else:
        np_ = 0
        fallos("presion", "-")
    crit = ""
    if np_ >= 2:
        crit = "el Mac lleva más de 2 minutos sin memoria"
    gb, txt = disco_libre()
    if gb < 2:
        crit = "al disco interno le quedan %s GB libres" % txt
    if not crit:
        muestra("OK  Memoria del Mac (presión %s)" % pres)
        return
    if motor_procesos():
        apagar_motor(fuerza=True)
        apunta("Motor de música apagado a la fuerza: %s" % crit)
        avisa("memoria", "He apagado el motor de música porque %s. Cierra Safari y Chrome y libera disco antes de crear." % crit)
    else:
        apunta_cada("memoria", "Atención: %s" % crit)
        avisa("memoria", "Atención: %s. Cierra Safari y Chrome y libera disco." % crit)


def recortar_registro():
    """El registro no crece sin fin."""
    if SECO:
        return
    try:
        with open(LOG, encoding="utf-8", errors="replace") as f:
            lineas = f.read().splitlines()
        if len(lineas) > 2000:
            tmp = LOG + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write("\n".join(lineas[-1000:]) + "\n")
            os.replace(tmp, LOG)
    except OSError:
        pass


def marcar_ultima():
    """Deja constancia de que se ha ejecutado (el panel de Cabra Beats enseña cuándo fue la última comprobación)."""
    if SECO:
        return
    try:
        os.makedirs(EST, exist_ok=True)
        with open(os.path.join(EST, "ultima"), "w") as f:
            f.write("%s\n" % ahora())
    except OSError:
        pass


def main():
    configurar()
    if not SECO:
        try:
            os.makedirs(EST, exist_ok=True)
        except OSError:
            pass
    marcar_ultima()
    for paso in (comprobar_puerta_ia, comprobar_cabra_beats, comprobar_motor, comprobar_pillow, comprobar_discos, red_de_seguridad):
        try:
            paso()
        except Exception as e:   # un fallo en una comprobación no impide las demás
            apunta("Error en «%s»: %s: %s" % (paso.__name__, type(e).__name__, e))
    recortar_registro()
    return 0


if __name__ == "__main__":
    main()
    sys.exit(0)

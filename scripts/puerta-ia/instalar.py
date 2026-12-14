#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Instala la PUERTA IA como único Ollama del Mac (arranca sola al encender, espera al T5 EVO, se reinicia si cae).
Retira los servidores sueltos anteriores (com.bookerbrody.ollama y el del puerto 11435) sin borrar nada: su plist queda en _antiguo/.
Uso:  python3 instalar.py                  instala todo
      python3 instalar.py --solo-arranque  solo cambia CÓMO arranca la puerta (el trabajo de launchd pasa a Python); no toca otros Ollama ni los archivos de claves
Si tras cambiarlo la puerta no responde (con el disco T5 conectado), deja el arranque anterior como estaba.
Pruebas: PUERTA_URL · PUERTA_MODELOS · PUERTA_PATRON (qué procesos se paran como «ollama serve») · PUERTA_COMPROBAR_S (segundos máximos esperando que responda)"""
import os
import sys
import time
import shutil
import subprocess
import urllib.request

HOME = os.path.expanduser("~")
AQUI = os.path.dirname(os.path.abspath(__file__))
DEST = os.path.join(HOME, "IslandCrewAI", "puerta-ia")
UID = os.getuid()
JOB = "es.islandcrew.puerta-ia"
PL = os.path.join(HOME, "Library", "LaunchAgents", JOB + ".plist")
URL = os.environ.get("PUERTA_URL") or "http://127.0.0.1:11434"
MODELOS_T5 = os.environ.get("PUERTA_MODELOS") or "/Volumes/T5 EVO/IslandCrew/ollama_models"
PATRON = os.environ.get("PUERTA_PATRON") or "ollama serve"
PYTHONS = ("/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/local/bin/python3", "/opt/homebrew/bin/python3", "/usr/bin/python3")
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>es.islandcrew.puerta-ia</string>
  <key>ProgramArguments</key><array><string>{python}</string><string>{dest}/puerta-ia.py</string></array>
  <key>EnvironmentVariables</key><dict><key>HOME</key><string>{home}</string><key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>{dest}/puerta-ia.log</string><key>StandardErrorPath</key><string>{dest}/puerta-ia.log</string>
</dict></plist>
"""
_ABRE = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def lanzar(*cmd):
    """Ejecuta un comando sin que su salida moleste; devuelve el código."""
    try:
        return subprocess.run(list(cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60).returncode
    except Exception:
        return 127


def python_estable():
    for c in PYTHONS:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return sys.executable


def escribir_atomico(ruta, texto):
    """Escribe sin dejar el archivo a medias y conservando sus permisos."""
    tmp = ruta + ".nuevo"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(texto)
    if os.path.exists(ruta):
        shutil.copymode(ruta, tmp)
    os.replace(tmp, ruta)


def responde():
    try:
        with _ABRE.open(URL + "/api/version", timeout=2):
            return True
    except Exception:
        return False


def procesos_ollama():
    """pids de los procesos «ollama serve» (como pkill -f)."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], stdout=subprocess.PIPE, universal_newlines=True).stdout
    res = []
    for l in out.splitlines():
        p = l.strip().split(None, 1)
        if len(p) == 2 and p[0].isdigit() and int(p[0]) != os.getpid() and PATRON in p[1]:
            res.append(int(p[0]))
    return res


def retirar_ollama_anteriores():
    for viejo in ("com.bookerbrody.ollama",):
        f = os.path.join(HOME, "Library", "LaunchAgents", viejo + ".plist")
        lanzar("launchctl", "bootout", "gui/%d/%s" % (UID, viejo))
        if os.path.isfile(f):
            shutil.move(f, os.path.join(DEST, "_antiguo", os.path.basename(f)))
            print("Retirado %s (copia en %s)" % (viejo, os.path.join(DEST, "_antiguo")))
    for pid in procesos_ollama():
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    time.sleep(2)


def cargar_trabajo():
    lanzar("launchctl", "bootout", "gui/%d/%s" % (UID, JOB))
    time.sleep(1)
    for _ in range(5):
        if lanzar("launchctl", "bootstrap", "gui/%d" % UID, PL) == 0:
            return True
        time.sleep(1)
    return False


def todas_las_apps_a_la_misma_direccion():
    """Todas las apps usan la misma dirección y carpeta de modelos (no se muestra nunca el contenido de los archivos de claves)."""
    env = os.path.join(HOME, ".islandcrew-env")
    try:
        with open(env, encoding="utf-8") as f:
            lineas = f.read().splitlines()
    except OSError:
        lineas = []
    lineas = [l for l in lineas if "OLLAMA_URL=" not in l and "OLLAMA_MODELS=" not in l and "OLLAMA_HOST=" not in l]
    lineas += ["export OLLAMA_URL=http://127.0.0.1:11434", 'export OLLAMA_MODELS="/Volumes/T5 EVO/IslandCrew/ollama_models"']
    escribir_atomico(env, "\n".join(lineas) + "\n")
    of = os.path.join(HOME, "callcenter", "ISLAND_CREW_AI_OFFICE", ".env")
    if os.path.isfile(of):
        with open(of, encoding="utf-8") as f:
            lineas = f.read().splitlines()
        escribir_atomico(of, "\n".join("OLLAMA_URL=http://127.0.0.1:11434" if l.startswith("OLLAMA_URL=") else l for l in lineas) + "\n")


def main(argv):
    solo = "--solo-arranque" in argv
    os.makedirs(os.path.join(DEST, "_antiguo"), exist_ok=True)
    origen = os.path.join(AQUI, "puerta-ia.py")
    if os.path.abspath(origen) != os.path.abspath(os.path.join(DEST, "puerta-ia.py")):
        shutil.copyfile(origen, os.path.join(DEST, "puerta-ia.py"))
    os.chmod(os.path.join(DEST, "puerta-ia.py"), 0o755)

    if not solo:
        retirar_ollama_anteriores()   # 1) Retirar los Ollama anteriores

    # 2) La puerta (si ya había un arranque, se guarda para poder volver atrás)
    previo = None
    if os.path.isfile(PL):
        with open(PL, encoding="utf-8") as f:
            previo = f.read()
    nuevo = PLIST.format(python=python_estable(), dest=DEST, home=HOME)
    os.makedirs(os.path.dirname(PL), exist_ok=True)
    if previo is not None and previo != nuevo:
        escribir_atomico(os.path.join(DEST, "_antiguo", JOB + ".plist.anterior"), previo)
    escribir_atomico(PL, nuevo)
    if solo and previo == nuevo and lanzar("launchctl", "print", "gui/%d/%s" % (UID, JOB)) == 0:
        print("El arranque en Python ya estaba instalado y cargado: no se toca.")
    elif not cargar_trabajo():
        print("No he podido cargar el trabajo de launchd.")
        return 1

    if not solo:
        todas_las_apps_a_la_misma_direccion()   # 3) Todas las apps a la misma dirección y carpeta de modelos

    # 4) Comprobación: si el disco está y la puerta no responde, se vuelve al arranque anterior
    hay_disco = os.path.isdir(os.path.join(MODELOS_T5, "manifests"))
    limite = time.time() + float(os.environ.get("PUERTA_COMPROBAR_S") or 120)
    while not responde() and time.time() < limite:
        time.sleep(min(5, max(0.2, limite - time.time())))
    if not responde() and hay_disco and previo is not None and previo != nuevo:
        print("La puerta no responde con el arranque nuevo: vuelvo al anterior.")
        escribir_atomico(PL, previo)
        cargar_trabajo()
        return 2
    if not hay_disco:
        print("El disco T5 EVO no está conectado: no se puede comprobar si responde (se abrirá sola cuando lo conectes).")
    else:
        old = os.path.join(DEST, "puerta-ia.sh")
        if os.path.isfile(old):   # el de bash ya no lo usa nadie: se aparta (no se borra)
            shutil.move(old, os.path.join(DEST, "_antiguo", "puerta-ia.sh"))
    sys.stdout.flush()
    subprocess.run([sys.executable, os.path.join(DEST, "puerta-ia.py"), "estado"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

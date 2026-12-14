#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Abre Cabra Beats Personal (programa propio, sin web ni Vercel ni localhost:3000).
La Suite abre «cabra-beats-lanzar.sh» con bash; ese archivo solo busca un Python y le pasa el relevo a este, que hace todo lo demás:
  1) si una versión anterior desvió el trabajador de la web a localhost, lo deja como estaba (solo si se guardó copia del archivo original);
  2) elige un Python que tenga Pillow (al abrirse desde la Suite el PATH cambia y puede salir uno sin Pillow);
  3) arranca cabra-beats-app.py con su salida en ~/IslandCrewAI/cabra-beats-app.log (sustituye a este proceso, como un «exec»).
Prueba: CB_LANZAR_SIN_ARRANCAR=1 hace todo menos arrancar el programa (dice qué Python y qué programa usaría)."""
import os
import sys
import shutil
import subprocess

HOME = os.path.expanduser("~")
IA = os.path.join(HOME, "IslandCrewAI")
ENV = os.path.join(HOME, ".islandcrew-env")


def carpeta_proyecto():
    d = os.path.join(HOME, "Downloads", "island-crew-web")
    return d if os.path.isdir(d) else os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))


def restaurar_url_del_trabajador():
    """Devuelve True si había que dejar el archivo de claves como estaba (y lo hace). No muestra nunca el contenido."""
    try:
        with open(ENV, encoding="utf-8", errors="replace") as f:
            desviado = "ISLANDCREW_URL=http://localhost:3000" in f.read()
    except OSError:
        return False
    copia = ENV + ".antes-de-cabra-beats"
    if not (desviado and os.path.isfile(copia)):
        return False
    shutil.copyfile(copia, ENV)
    subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/es.islandcrew.fabrica" % os.getuid()], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def elegir_python():
    """El primer Python que carga Pillow (las portadas lo necesitan)."""
    candidatos = [os.path.join(IA, "ACE-Step-1.5", ".venv", "bin", "python3"), "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
                  "/usr/local/bin/python3", shutil.which("python3"), "/opt/homebrew/bin/python3", "/usr/bin/python3"]
    for c in candidatos:
        if c and os.access(c, os.X_OK):
            if subprocess.run([c, "-c", "from PIL import Image"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return c
    return shutil.which("python3") or "/usr/bin/python3"


def main():
    os.makedirs(IA, exist_ok=True)
    restaurada = restaurar_url_del_trabajador()
    py = elegir_python()
    app = os.path.join(carpeta_proyecto(), "scripts", "cabra-beats-app.py")
    if os.environ.get("CB_LANZAR_SIN_ARRANCAR"):
        print("python: %s\napp: %s\nurl_restaurada: %s" % (py, app, "sí" if restaurada else "no"))
        return 0
    log = os.open(os.path.join(IA, "cabra-beats-app.log"), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    os.dup2(log, 1)
    os.dup2(log, 2)
    os.close(log)
    os.execv(py, [py, app])   # no vuelve: este proceso pasa a ser Cabra Beats


if __name__ == "__main__":
    sys.exit(main())

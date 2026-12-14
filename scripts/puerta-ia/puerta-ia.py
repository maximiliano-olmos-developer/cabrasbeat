#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PUERTA IA · un único Ollama compartido por todas las apps del Mac (Cabra Beats, Oficina, fábrica, Suite, Booker Brody…)
Todas entran por la misma dirección: http://127.0.0.1:11434 — a la vez y por igual (cola compartida, sin segundos servidores).
Uso:  puerta-ia.py            → arranca el servidor (lo usa el LaunchAgent es.islandcrew.puerta-ia)
      puerta-ia.py estado     → muestra si está viva, qué modelos hay y cuáles están cargados en memoria
      puerta-ia.py reiniciar  → reinicia la puerta
Pruebas: PUERTA_OLLAMA (programa que arranca) · PUERTA_MODELOS (carpeta de modelos) · PUERTA_URL · PUERTA_ESPERA (segundos entre mirar si está el disco)"""
import os
import sys
import json
import time
import shutil
import subprocess
import urllib.request

MODELOS_T5 = os.environ.get("PUERTA_MODELOS") or "/Volumes/T5 EVO/IslandCrew/ollama_models"
URL = os.environ.get("PUERTA_URL") or "http://127.0.0.1:11434"
_ABRE = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def ollama_bin():
    return os.environ.get("PUERTA_OLLAMA") or shutil.which("ollama") or "/opt/homebrew/bin/ollama"


def pedir(ruta, t=5):
    with _ABRE.open(URL + ruta, timeout=t) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def estado():
    try:
        pedir("/api/version", 3)
    except Exception:
        print("Puerta IA: APAGADA. ¿Está conectado el disco T5 EVO? Registro: ~/IslandCrewAI/puerta-ia/puerta-ia.log")
        return 0
    print("Puerta IA: VIVA en " + URL)
    print("Modelos disponibles:")
    try:
        for m in pedir("/api/tags")["models"]:
            print("  ·", m["name"])
    except Exception:
        print("  (no se ha podido leer la lista)")
    print("Cargados en memoria ahora:")
    try:
        cargados = pedir("/api/ps")["models"]
        for m in cargados:
            print("  ·", m["name"])
        if not cargados:
            print("  (ninguno, se cargan al pedirlos)")
    except Exception:
        print("  (no se ha podido leer)")
    return 0


def reiniciar():
    r = subprocess.run(["launchctl", "kickstart", "-k", "gui/%d/es.islandcrew.puerta-ia" % os.getuid()])
    if r.returncode == 0:
        print("Puerta IA reiniciada.")
    return 0


def arrancar():
    # Espera al disco T5 EVO (no se cierra: en cuanto lo conectas, la puerta se abre sola)
    while not os.path.isdir(os.path.join(MODELOS_T5, "manifests")):
        print("%s esperando al disco T5 EVO…" % time.strftime("%Y-%m-%d %H:%M:%S"), flush=True)
        time.sleep(float(os.environ.get("PUERTA_ESPERA") or 15))
    os.environ.update({
        "OLLAMA_HOST": "127.0.0.1:11434",
        "OLLAMA_MODELS": MODELOS_T5,
        "OLLAMA_NUM_PARALLEL": "1",          # una petición a la vez, las demás en cola: menos memoria
        "OLLAMA_MAX_LOADED_MODELS": "1",     # un solo modelo en memoria (16 GB)
        "OLLAMA_MAX_QUEUE": "256",           # el resto espera su turno en orden de llegada: nadie se queda fuera
        "OLLAMA_KEEP_ALIVE": "5m",           # se suelta pronto para dejar memoria a la música
        "OLLAMA_FLASH_ATTENTION": "1",
        "OLLAMA_KV_CACHE_TYPE": "q8_0",      # menos memoria por conversación
    })
    exe = ollama_bin()
    os.execv(exe, [exe, "serve"])   # no vuelve: este proceso pasa a ser Ollama


def main(argv):
    orden = argv[1] if len(argv) > 1 else ""
    if orden == "estado":
        return estado()
    if orden == "reiniciar":
        return reiniciar()
    return arrancar()


if __name__ == "__main__":
    sys.exit(main(sys.argv))

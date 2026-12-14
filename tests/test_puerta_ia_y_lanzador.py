#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas de la Puerta IA (scripts/puerta-ia/puerta-ia.py e instalar.py) y del lanzador de Cabra Beats (scripts/cabra-beats-lanzar.py y su puente de bash).
Se ejecutan con:   python3 tests/test_puerta_ia_y_lanzador.py        (desde la carpeta del proyecto, en el Mac)
No tocan nada real: usan una carpeta «HOME» temporal, un Ollama de mentira, un «launchctl» de mentira y servidores falsos en localhost."""
import os
import sys
import json
import time
import shutil
import socket
import tempfile
import threading
import subprocess
import unittest
import http.server

sys.dont_write_bytecode = True
RAIZ = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
PUERTA = os.path.join(RAIZ, "scripts", "puerta-ia", "puerta-ia.py")
INSTALAR = os.path.join(RAIZ, "scripts", "puerta-ia", "instalar.py")
LANZAR_PY = os.path.join(RAIZ, "scripts", "cabra-beats-lanzar.py")
LANZAR_SH = os.path.join(RAIZ, "scripts", "cabra-beats-lanzar.sh")


def leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def escribir(ruta, texto, modo="w"):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, modo, encoding="utf-8") as f:
        f.write(texto)


def puerto_cerrado():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class _H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        r = self.server.rutas.get(self.path.split("?")[0]) or (404, "")
        data = r[1].encode("utf-8")
        self.send_response(r[0])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Casa(unittest.TestCase):
    """Un «HOME» de mentira con programas falsos en el PATH."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="puertatest.")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.bin = os.path.join(self.tmp, "bin")
        self.llamadas = os.path.join(self.tmp, "llamadas.log")
        os.makedirs(self.home)
        os.makedirs(self.bin)
        self.stub("launchctl")
        self.servidores = []
        self.addCleanup(self.cerrar_servidores)

    def stub(self, nombre, cuerpo=""):
        """Programa de mentira: anota cómo lo han llamado (y qué variables de Ollama ve)."""
        ruta = os.path.join(self.bin, nombre)
        escribir(ruta, "#!%s\nimport sys, os, json\n%s\nopen(%r, 'a').write(json.dumps({'cmd': os.path.basename(sys.argv[0]), 'args': sys.argv[1:], "
                       "'env': {k: v for k, v in os.environ.items() if k.startswith('OLLAMA_')}}) + '\\n')\n" % (sys.executable, cuerpo, self.llamadas))
        os.chmod(ruta, 0o755)
        return ruta

    def servidor(self, rutas):
        h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        h.rutas = rutas
        threading.Thread(target=h.serve_forever, daemon=True).start()
        self.servidores.append(h)
        return "http://127.0.0.1:%d" % h.server_address[1]

    def cerrar_servidores(self):
        for h in self.servidores:
            h.shutdown()
            h.server_close()

    def llamadas_a(self, nombre):
        return [json.loads(l) for l in (leer(self.llamadas) or "").splitlines() if l.strip() and json.loads(l)["cmd"] == nombre]

    def entorno(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("OLLAMA_", "PUERTA_", "CB_"))}   # nada heredado del Mac real
        env.update({"HOME": self.home, "PATH": self.bin + os.pathsep + env.get("PATH", "")})
        env.update({k: str(v) for k, v in extra.items()})
        return env

    def correr(self, cmd, timeout=60, **extra):
        r = subprocess.run(cmd, env=self.entorno(**extra), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=timeout)
        return r.returncode, r.stdout


class PuertaIA(Casa):
    def modelos(self, con_disco=True):
        d = os.path.join(self.tmp, "modelos")
        os.makedirs(os.path.join(d, "manifests") if con_disco else d, exist_ok=True)
        return d

    def test_arrancar_pone_las_variables_y_lanza_ollama(self):
        ollama = self.stub("ollama-falso")
        rc, out = self.correr([sys.executable, PUERTA], PUERTA_OLLAMA=ollama, PUERTA_MODELOS=self.modelos(), PUERTA_ESPERA="0.1")
        self.assertEqual(rc, 0, out)
        (ll,) = self.llamadas_a("ollama-falso")
        self.assertEqual(ll["args"], ["serve"])
        self.assertEqual(ll["env"], {"OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_MODELS": os.path.join(self.tmp, "modelos"), "OLLAMA_NUM_PARALLEL": "1",
                                     "OLLAMA_MAX_LOADED_MODELS": "1", "OLLAMA_MAX_QUEUE": "256", "OLLAMA_KEEP_ALIVE": "5m", "OLLAMA_FLASH_ATTENTION": "1",
                                     "OLLAMA_KV_CACHE_TYPE": "q8_0"})

    def test_espera_al_disco_y_arranca_en_cuanto_aparece(self):
        ollama = self.stub("ollama-falso")
        d = self.modelos(con_disco=False)
        log = os.path.join(self.tmp, "salida.log")
        with open(log, "w") as f:
            p = subprocess.Popen([sys.executable, PUERTA], env=self.entorno(PUERTA_OLLAMA=ollama, PUERTA_MODELOS=d, PUERTA_ESPERA="0.2"), stdout=f, stderr=subprocess.STDOUT)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        time.sleep(1.0)
        self.assertIsNone(p.poll(), "sin el disco tiene que seguir esperando (no se cierra)")
        self.assertIn("esperando al disco T5 EVO", leer(log))
        self.assertEqual(self.llamadas_a("ollama-falso"), [])
        os.makedirs(os.path.join(d, "manifests"))
        self.assertEqual(p.wait(timeout=10), 0)
        self.assertEqual(len(self.llamadas_a("ollama-falso")), 1, "en cuanto aparece el disco arranca Ollama")

    def test_estado_viva(self):
        url = self.servidor({"/api/version": (200, "{}"), "/api/tags": (200, json.dumps({"models": [{"name": "qwen2.5:7b"}, {"name": "otro:1b"}]})),
                             "/api/ps": (200, json.dumps({"models": [{"name": "qwen2.5:7b"}]}))})
        rc, out = self.correr([sys.executable, PUERTA, "estado"], PUERTA_URL=url)
        self.assertEqual(rc, 0)
        for t in ("Puerta IA: VIVA en " + url, "Modelos disponibles:", "  · qwen2.5:7b", "  · otro:1b", "Cargados en memoria ahora:"):
            self.assertIn(t, out)
        self.assertNotIn("(ninguno", out)

    def test_estado_viva_sin_modelos_cargados(self):
        url = self.servidor({"/api/version": (200, "{}"), "/api/tags": (200, json.dumps({"models": []})), "/api/ps": (200, json.dumps({"models": []}))})
        _, out = self.correr([sys.executable, PUERTA, "estado"], PUERTA_URL=url)
        self.assertIn("(ninguno, se cargan al pedirlos)", out)

    def test_estado_apagada(self):
        rc, out = self.correr([sys.executable, PUERTA, "estado"], PUERTA_URL="http://127.0.0.1:%d" % puerto_cerrado())
        self.assertEqual(rc, 0)
        self.assertIn("Puerta IA: APAGADA", out)

    def test_reiniciar_pide_el_reinicio_a_launchd(self):
        rc, out = self.correr([sys.executable, PUERTA, "reiniciar"])
        self.assertEqual(rc, 0)
        self.assertIn("Puerta IA reiniciada.", out)
        (ll,) = self.llamadas_a("launchctl")
        self.assertEqual(ll["args"], ["kickstart", "-k", "gui/%d/es.islandcrew.puerta-ia" % os.getuid()])


class Instalacion(Casa):
    PLIST_BASH = ("<plist><dict><key>Label</key><string>es.islandcrew.puerta-ia</string><key>ProgramArguments</key>"
                  "<array><string>/bin/bash</string><string>%s/IslandCrewAI/puerta-ia/puerta-ia.sh</string></array></dict></plist>")

    def preparar_bash_antiguo(self):
        self.dest = os.path.join(self.home, "IslandCrewAI", "puerta-ia")
        self.pl = os.path.join(self.home, "Library", "LaunchAgents", "es.islandcrew.puerta-ia.plist")
        escribir(os.path.join(self.dest, "puerta-ia.sh"), "#!/bin/bash\n")
        escribir(self.pl, self.PLIST_BASH % self.home)
        self.viejo = leer(self.pl)
        self.env_secreto = os.path.join(self.home, ".islandcrew-env")
        escribir(self.env_secreto, "export CRON_SECRET=valor-secreto\nexport ISLANDCREW_URL=http://localhost:3000\n")
        self.secreto_antes = leer(self.env_secreto)

    def modelos(self, con_disco=True):
        d = os.path.join(self.tmp, "modelos")
        os.makedirs(os.path.join(d, "manifests") if con_disco else d, exist_ok=True)
        return d

    def instalar(self, *args, **extra):
        return self.correr([sys.executable, INSTALAR] + list(args), **extra)

    def test_solo_arranque_cambia_bash_por_python_sin_tocar_nada_mas(self):
        self.preparar_bash_antiguo()
        url = self.servidor({"/api/version": (200, "{}"), "/api/tags": (200, '{"models": []}'), "/api/ps": (200, '{"models": []}')})
        rc, out = self.instalar("--solo-arranque", PUERTA_URL=url, PUERTA_MODELOS=self.modelos(), PUERTA_COMPROBAR_S="5")
        self.assertEqual(rc, 0, out)
        plist = leer(self.pl)
        self.assertIn(os.path.join(self.dest, "puerta-ia.py"), plist)
        self.assertNotIn("/bin/bash", plist)
        self.assertIn("<key>KeepAlive</key><true/>", plist)
        self.assertEqual(leer(os.path.join(self.dest, "_antiguo", "es.islandcrew.puerta-ia.plist.anterior")), self.viejo, "se guarda el arranque anterior")
        self.assertFalse(os.path.exists(os.path.join(self.dest, "puerta-ia.sh")))
        self.assertTrue(os.path.exists(os.path.join(self.dest, "_antiguo", "puerta-ia.sh")), "el de bash se aparta, no se borra")
        self.assertTrue(os.access(os.path.join(self.dest, "puerta-ia.py"), os.X_OK))
        self.assertEqual([c["args"][0] for c in self.llamadas_a("launchctl")], ["bootout", "bootstrap"])
        self.assertEqual(leer(self.env_secreto), self.secreto_antes, "el archivo de claves no se toca")
        self.assertIn("Puerta IA: VIVA", out)

    def test_si_la_puerta_no_responde_vuelve_al_arranque_anterior(self):
        self.preparar_bash_antiguo()
        rc, out = self.instalar("--solo-arranque", PUERTA_URL="http://127.0.0.1:%d" % puerto_cerrado(), PUERTA_MODELOS=self.modelos(), PUERTA_COMPROBAR_S="1")
        self.assertEqual(rc, 2, out)
        self.assertIn("vuelvo al anterior", out)
        self.assertEqual(leer(self.pl), self.viejo, "el arranque anterior vuelve a estar como antes")
        self.assertEqual([c["args"][0] for c in self.llamadas_a("launchctl")], ["bootout", "bootstrap", "bootout", "bootstrap"])
        self.assertTrue(os.path.exists(os.path.join(self.dest, "puerta-ia.sh")), "y el script de bash sigue donde estaba")

    def test_sin_el_disco_no_se_puede_comprobar_y_no_se_vuelve_atras(self):
        self.preparar_bash_antiguo()
        rc, out = self.instalar("--solo-arranque", PUERTA_URL="http://127.0.0.1:%d" % puerto_cerrado(), PUERTA_MODELOS=self.modelos(con_disco=False), PUERTA_COMPROBAR_S="1")
        self.assertEqual(rc, 0, out)
        self.assertIn("no está conectado", out)
        self.assertIn("puerta-ia.py", leer(self.pl))
        self.assertTrue(os.path.exists(os.path.join(self.dest, "puerta-ia.sh")), "sin poder comprobarlo, el viejo no se aparta")

    def test_repetir_la_instalacion_no_reinicia_nada(self):
        self.preparar_bash_antiguo()
        url = self.servidor({"/api/version": (200, "{}"), "/api/tags": (200, '{"models": []}'), "/api/ps": (200, '{"models": []}')})
        self.instalar("--solo-arranque", PUERTA_URL=url, PUERTA_MODELOS=self.modelos(), PUERTA_COMPROBAR_S="5")
        antes = len(self.llamadas_a("launchctl"))
        rc, out = self.instalar("--solo-arranque", PUERTA_URL=url, PUERTA_MODELOS=self.modelos(), PUERTA_COMPROBAR_S="5")
        self.assertEqual(rc, 0, out)
        self.assertIn("ya estaba instalado", out)
        nuevas = [c["args"][0] for c in self.llamadas_a("launchctl")][antes:]
        self.assertEqual(nuevas, ["print"], "solo mira si está cargado: no lo descarga ni lo vuelve a cargar")

    def test_instalacion_completa_toca_solo_lo_suyo(self):
        self.preparar_bash_antiguo()
        escribir(self.env_secreto, "export CRON_SECRET=valor-secreto\nexport OLLAMA_URL=http://127.0.0.1:11435\nexport OLLAMA_HOST=0.0.0.0\n")
        escribir(os.path.join(self.home, "Library", "LaunchAgents", "com.bookerbrody.ollama.plist"), "<plist/>")
        office = os.path.join(self.home, "callcenter", "ISLAND_CREW_AI_OFFICE", ".env")
        escribir(office, "OLLAMA_URL=http://127.0.0.1:11435\nOTRA=1\n")
        url = self.servidor({"/api/version": (200, "{}"), "/api/tags": (200, '{"models": []}'), "/api/ps": (200, '{"models": []}')})
        rc, out = self.instalar(PUERTA_URL=url, PUERTA_MODELOS=self.modelos(), PUERTA_COMPROBAR_S="5", PUERTA_PATRON="no-hay-ningun-ollama-%d" % os.getpid())
        self.assertEqual(rc, 0, out)
        self.assertIn("Retirado com.bookerbrody.ollama", out)
        self.assertFalse(os.path.exists(os.path.join(self.home, "Library", "LaunchAgents", "com.bookerbrody.ollama.plist")))
        self.assertTrue(os.path.exists(os.path.join(self.dest, "_antiguo", "com.bookerbrody.ollama.plist")))
        env = leer(self.env_secreto)
        self.assertIn("export CRON_SECRET=valor-secreto\n", env, "lo que no es de Ollama se queda igual")
        self.assertNotIn("11435", env)
        self.assertNotIn("0.0.0.0", env)
        self.assertTrue(env.endswith('export OLLAMA_URL=http://127.0.0.1:11434\nexport OLLAMA_MODELS="/Volumes/T5 EVO/IslandCrew/ollama_models"\n'))
        self.assertEqual(leer(office), "OLLAMA_URL=http://127.0.0.1:11434\nOTRA=1\n")


class Lanzador(Casa):
    def test_elige_python_y_programa(self):
        rc, out = self.correr([sys.executable, LANZAR_PY], CB_LANZAR_SIN_ARRANCAR="1")
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r"python: /\S+python\S*\n")
        self.assertIn("app: " + os.path.join(RAIZ, "scripts", "cabra-beats-app.py"), out)
        self.assertIn("url_restaurada: no", out)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "IslandCrewAI")))

    def test_deja_el_trabajador_como_estaba_si_hay_copia(self):
        env = os.path.join(self.home, ".islandcrew-env")
        escribir(env, "ISLANDCREW_URL=http://localhost:3000\nX=1\n")
        escribir(env + ".antes-de-cabra-beats", "ISLANDCREW_URL=https://ejemplo.invalid\nX=1\n")
        rc, out = self.correr([sys.executable, LANZAR_PY], CB_LANZAR_SIN_ARRANCAR="1")
        self.assertIn("url_restaurada: sí", out)
        self.assertEqual(leer(env), "ISLANDCREW_URL=https://ejemplo.invalid\nX=1\n")
        (ll,) = self.llamadas_a("launchctl")
        self.assertEqual(ll["args"], ["kickstart", "-k", "gui/%d/es.islandcrew.fabrica" % os.getuid()])
        self.assertNotIn("ejemplo.invalid", out, "no se muestra nunca el contenido del archivo de claves")

    def test_sin_copia_no_toca_el_archivo_de_claves(self):
        env = os.path.join(self.home, ".islandcrew-env")
        escribir(env, "ISLANDCREW_URL=http://localhost:3000\nX=1\n")
        _, out = self.correr([sys.executable, LANZAR_PY], CB_LANZAR_SIN_ARRANCAR="1")
        self.assertIn("url_restaurada: no", out)
        self.assertEqual(leer(env), "ISLANDCREW_URL=http://localhost:3000\nX=1\n")
        self.assertEqual(self.llamadas_a("launchctl"), [])

    def test_el_puente_de_bash_llega_al_lanzador_de_python(self):
        rc, out = self.correr(["bash", LANZAR_SH], CB_LANZAR_SIN_ARRANCAR="1")
        self.assertEqual(rc, 0, out)
        self.assertIn("app: " + os.path.join(RAIZ, "scripts", "cabra-beats-app.py"), out)

    def test_arranca_de_verdad_el_programa_con_su_salida_en_el_registro(self):
        """Con un «cabra-beats-app.py» de mentira en una copia del proyecto: el lanzador tiene que pasar a ser ese programa y dejar su salida en el registro."""
        proyecto = os.path.join(self.home, "Downloads", "island-crew-web")
        escribir(os.path.join(proyecto, "scripts", "cabra-beats-app.py"), "import sys\nprint('arrancado de mentira', sys.argv[0].split('/')[-1])\nsys.stderr.write('y un error\\n')\n")
        rc, out = self.correr([sys.executable, LANZAR_PY])
        self.assertEqual(rc, 0, out)
        log = leer(os.path.join(self.home, "IslandCrewAI", "cabra-beats-app.log"))
        self.assertIn("arrancado de mentira cabra-beats-app.py", log)
        self.assertIn("y un error", log)


if __name__ == "__main__":
    unittest.main(verbosity=2)

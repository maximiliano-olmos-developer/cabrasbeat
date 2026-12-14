#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas del vigilante (scripts/puerta-ia/vigilante.py) y de cómo Cabra Beats lo instala.
Se ejecutan con:   python3 tests/test_vigilante.py        (desde la carpeta del proyecto, en el Mac)
No tocan nada real: usan carpetas temporales, procesos falsos con nombres únicos, servidores falsos en localhost
y programas «open», «launchctl» y «osascript» de mentira que solo anotan con qué los han llamado."""
import os
import sys
import json
import time
import uuid
import shutil
import socket
import tempfile
import threading
import subprocess
import unittest
import contextlib
import http.server
import importlib.util
import io

sys.dont_write_bytecode = True
RAIZ = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
VIG = os.path.join(RAIZ, "scripts", "puerta-ia", "vigilante.py")
APP = os.path.join(RAIZ, "scripts", "cabra-beats-app.py")


def leer(ruta):
    try:
        with open(ruta, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def escribir(ruta, texto, modo="w"):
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
        r = self.server.rutas.get(self.path.split("?")[0]) or self.server.rutas.get("*") or (404, "")
        data = r[1].encode("utf-8")
        self.send_response(r[0])
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


class Servidor:
    """Servidor HTTP falso en localhost; las rutas se pueden cambiar entre una pasada y otra."""

    def __init__(self, rutas):
        self.h = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.h.rutas = rutas
        self.rutas = rutas
        self.puerto = self.h.server_address[1]
        threading.Thread(target=self.h.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.puerto

    def cerrar(self):
        self.h.shutdown()
        self.h.server_close()


class Entorno:
    """Un «Mac de mentira» para una prueba: carpeta temporal, programas falsos y variables VIG_* que apuntan a ella."""

    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix="vigtest.")
        self.tok = uuid.uuid4().hex[:8]
        self.base = os.path.join(self.tmp, "base")
        self.info = os.path.join(self.tmp, "cabra-beats-app.json")
        self.salida = os.path.join(self.tmp, "salida-voluntaria")
        self.logapp = os.path.join(self.tmp, "cabra-beats-app.log")
        self.logace = os.path.join(self.tmp, "acestep.log")
        self.t5 = os.path.join(self.tmp, "t5")
        self.app = os.path.join(self.tmp, "Cabra Beats Falsa.app")
        self.bin = os.path.join(self.tmp, "bin")
        self.llamadas = os.path.join(self.tmp, "llamadas.log")
        for d in (self.t5, self.app, self.bin):
            os.makedirs(d)
        for n in ("open", "launchctl", "osascript", "pip-falso", "python-falso"):
            self.stub(n)
        self.procs = []
        self.servidores = []
        self.ollama = self.servidor({"/api/version": (200, "{}")})
        self.cerrado = "http://127.0.0.1:%d" % puerto_cerrado()
        self.env = {
            "VIG_DIR": self.base, "VIG_INFO": self.info, "VIG_SALIDA": self.salida, "VIG_LOGAPP": self.logapp, "VIG_LOGACE": self.logace,
            "VIG_APPCB": self.app, "VIG_OLLAMA": self.ollama.url, "VIG_ACE": self.cerrado, "VIG_T5": self.t5,
            "VIG_SERV_PAT": "servidor-falso-" + self.tok, "VIG_MOTOR": "motor-falso-%s|arranque-falso-%s" % (self.tok, self.tok),
            "VIG_VENTANA": "ventana-falsa-" + self.tok, "VIG_PROCVENT": "sin-proceso-" + self.tok,
            "VIG_LIB": "50.0", "VIG_PRES": "1", "VIG_ESPERA": "0.2",
            "VIG_PYTHONS": os.path.join(self.bin, "python-falso"), "VIG_PIP": os.path.join(self.bin, "pip-falso"),
            "PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
        }

    def stub(self, nombre):
        """Programa de mentira: anota cómo lo han llamado y devuelve el código que haya en <nombre>.rc (0 si no hay)."""
        ruta = os.path.join(self.bin, nombre)
        with open(ruta, "w") as f:
            f.write("#!%s\n" % sys.executable)
            f.write("import sys, os, json\n")
            f.write("open(%r, 'a').write(json.dumps([os.path.basename(sys.argv[0])] + sys.argv[1:]) + '\\n')\n" % self.llamadas)
            f.write("rc = os.path.join(%r, os.path.basename(sys.argv[0]) + '.rc')\n" % self.bin)
            f.write("sys.exit(int(open(rc).read()) if os.path.exists(rc) else 0)\n")
        os.chmod(ruta, 0o755)

    def devolver(self, nombre, codigo):
        with open(os.path.join(self.bin, nombre + ".rc"), "w") as f:
            f.write(str(codigo))

    def servidor(self, rutas):
        s = Servidor(rutas)
        self.servidores.append(s)
        return s

    def falso(self, nombre):
        """Proceso falso cuyo nombre de archivo (y por tanto su línea de comandos) lleva una marca única."""
        ruta = os.path.join(self.tmp, "%s-%s.py" % (nombre, self.tok))
        with open(ruta, "w") as f:
            f.write("import time\ntime.sleep(600)\n")
        p = subprocess.Popen([sys.executable, ruta])
        self.procs.append(p)
        time.sleep(0.4)
        return p

    def pid_muerto(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait()
        return p.pid

    def escribe_info(self, pid, port):
        with open(self.info, "w") as f:
            json.dump({"pid": pid, "port": port}, f)

    def correr(self, seco=False, **extra):
        env = dict(os.environ)
        env.pop("VIGILANTE_SECO", None)
        env.update(self.env)
        env.update({k: str(v) for k, v in extra.items()})
        if seco:
            env["VIGILANTE_SECO"] = "1"
        r = subprocess.run([sys.executable, VIG], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=180)
        return r.returncode, r.stdout

    def registro(self):
        return leer(os.path.join(self.base, "vigilante.log")) or ""

    def llamadas_a(self, nombre):
        todas = [json.loads(l) for l in (leer(self.llamadas) or "").splitlines() if l.strip()]
        return [l[1:] for l in todas if l[0] == nombre]

    def limpiar(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
        for s in self.servidores:
            s.cerrar()
        shutil.rmtree(self.tmp, ignore_errors=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.e = Entorno()
        self.addCleanup(self.e.limpiar)

    def murio(self, p, seg=6):
        try:
            p.wait(timeout=seg)
            return True
        except subprocess.TimeoutExpired:
            return False

    def hay(self, texto, dentro):
        self.assertIn(texto, dentro, "No aparece «%s» en:\n%s" % (texto, dentro))

    def no_hay(self, texto, dentro):
        self.assertNotIn(texto, dentro, "No debería aparecer «%s» en:\n%s" % (texto, dentro))


class Pasada(Base):
    def test_pasada_normal_con_todo_bien(self):
        srv = self.e.servidor({"*": (200, "pagina")})
        self.e.escribe_info(os.getpid(), srv.puerto)
        rc, out = self.e.correr()
        self.assertEqual(rc, 0)
        for t in ("OK  Puerta IA (Ollama)", "OK  Cabra Beats (abierta)", "--  Motor de música apagado", "OK  Pillow (portadas)", "OK  Disco T5 EVO",
                  "OK  Disco interno: 50.0 GB libres", "OK  Memoria del Mac (presión 1)"):
            self.hay(t, out)
        self.assertEqual(self.e.registro(), "", "si todo va bien no tiene que escribir nada en el registro")
        self.assertTrue(os.path.isfile(os.path.join(self.e.base, ".vigilante", "ultima")), "tiene que dejar constancia de que se ha ejecutado")

    def test_modo_seco_no_toca_nada(self):
        motor = self.e.falso("motor-falso")
        rc, out = self.e.correr(seco=True, VIG_LIB="1.5", VIG_PRES="4")
        self.assertEqual(rc, 0)
        self.hay("SECO: pararía el proceso", out)
        self.assertIsNone(motor.poll(), "en modo seco el motor tiene que seguir vivo")
        self.assertFalse(os.path.exists(self.e.base), "en modo seco no crea ni carpetas ni registro")
        self.assertEqual(self.e.llamadas_a("osascript"), [], "en modo seco no avisa")

    def test_un_fallo_en_una_comprobacion_no_para_las_demas(self):
        spec = importlib.util.spec_from_file_location("vigilante_prueba", VIG)
        v = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(v)
        antes = dict(os.environ)
        os.environ.update(self.e.env)
        try:
            def roto():
                raise RuntimeError("fallo de prueba")
            v.comprobar_cabra_beats = roto
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                v.main()
        finally:
            os.environ.clear()
            os.environ.update(antes)
        out = buf.getvalue()
        self.hay("fallo de prueba", out)
        self.hay("OK  Disco T5 EVO", out)
        self.hay("OK  Memoria del Mac", out)

    def test_info_corrupto_no_rompe_nada(self):
        with open(self.e.info, "w") as f:
            f.write("esto no es json {{{")
        rc, out = self.e.correr()
        self.assertEqual(rc, 0)
        self.hay("cerrada (normal)", out)

    def test_el_registro_se_recorta(self):
        os.makedirs(self.e.base)
        with open(os.path.join(self.e.base, "vigilante.log"), "w") as f:
            f.write("".join("linea %d\n" % i for i in range(2100)))
        self.e.correr()
        lineas = self.e.registro().splitlines()
        self.assertLessEqual(len(lineas), 1001)
        self.assertEqual(lineas[-1], "linea 2099")


class Motor(Base):
    def test_disco_casi_lleno_apaga_el_motor_a_la_fuerza(self):
        motor = self.e.falso("motor-falso")
        rc, out = self.e.correr(VIG_LIB="1.5")
        self.assertTrue(self.murio(motor), "el motor tenía que apagarse")
        self.hay("Motor de música apagado a la fuerza: al disco interno le quedan 1.5 GB libres", self.e.registro())
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_memoria_critica_hace_falta_verla_dos_veces(self):
        motor = self.e.falso("motor-falso")
        self.e.correr(VIG_PRES="4")
        self.assertIsNone(motor.poll(), "a la primera no se apaga")
        self.e.correr(VIG_PRES="4")
        self.assertTrue(self.murio(motor), "a la segunda sí")
        self.hay("el Mac lleva más de 2 minutos sin memoria", self.e.registro())

    def test_motor_sin_dueno_se_apaga_a_la_segunda(self):
        ace = self.e.servidor({"/health": (200, "{}"), "/v1/stats": (200, '{"data": {"jobs": {"running": 0, "queued": 0}}}')})
        motor = self.e.falso("motor-falso")
        _, out = self.e.correr(VIG_ACE=ace.url)
        self.hay("encendido sin Cabra Beats ni tareas (1)", out)
        self.assertIsNone(motor.poll())
        self.e.correr(VIG_ACE=ace.url)
        self.assertTrue(self.murio(motor))
        self.hay("nadie lo estaba usando", self.e.registro())

    def test_motor_con_una_tarea_en_marcha_no_se_toca(self):
        rutas = {"/health": (200, "{}"), "/v1/stats": (200, '{"data": {"jobs": {"running": 1, "queued": 0}}}')}
        ace = self.e.servidor(rutas)
        motor = self.e.falso("motor-falso")
        for _ in range(3):
            self.e.correr(VIG_ACE=ace.url)
        self.assertIsNone(motor.poll(), "con una tarea en marcha no se puede apagar")
        rutas["/v1/stats"] = (200, '{"data": {"jobs": {"running": 0, "queued": 0}}}')
        self.e.correr(VIG_ACE=ace.url)
        self.e.correr(VIG_ACE=ace.url)
        self.assertTrue(self.murio(motor), "cuando ya no hace nada, sí")

    def test_motor_colgado_se_reinicia_a_la_tercera(self):
        motor = self.e.falso("motor-falso")
        self.e.falso("servidor-falso")   # hay programa: no es un motor huérfano
        self.e.correr()
        self.e.correr()
        self.assertIsNone(motor.poll(), "con 2 fallos todavía no")
        self.e.correr()
        self.assertTrue(self.murio(motor))
        self.hay("Motor de música colgado: reiniciado", self.e.registro())

    def test_motor_colgado_pero_el_programa_esta_trabajando_no_se_toca(self):
        motor = self.e.falso("motor-falso")
        self.e.falso("servidor-falso")
        with open(self.e.logapp, "w") as f:
            f.write("trabajando\n")
        for _ in range(3):
            self.e.correr()
        self.assertIsNone(motor.poll())


class CabraBeats(Base):
    def caida_con_ventana(self, puerto=8765):
        self.e.escribe_info(self.e.pid_muerto(), puerto)
        return self.e.falso("ventana-falsa")

    def test_caida_con_ventana_se_reabre_a_la_segunda(self):
        self.caida_con_ventana()
        _, out = self.e.correr()
        self.hay("se ha caído con la ventana abierta (1)", out)
        self.assertEqual(self.e.llamadas_a("open"), [], "a la primera todavía no (puede ser un cierre normal)")
        self.e.correr()
        self.assertEqual(self.e.llamadas_a("open"), [["-g", "-n", "--env", "CB_NO_VENTANA=1", "--env", "CB_PUERTO=8765", self.e.app]])
        self.hay("Cabra Beats reabierta sola (puerto 8765)", self.e.registro())

    def test_en_modo_seco_no_se_abre_nada(self):
        self.caida_con_ventana()
        self.e.correr(seco=True)
        _, out = self.e.correr(seco=True)
        self.assertEqual(self.e.llamadas_a("open"), [])
        self.assertFalse(os.path.exists(self.e.base))

    def test_si_la_cerraste_tu_no_se_reabre(self):
        self.caida_con_ventana()
        open(self.e.salida, "w").close()
        for _ in range(3):
            _, out = self.e.correr()
        self.hay("cerrada por ti", out)
        self.assertEqual(self.e.llamadas_a("open"), [])

    def test_sin_ventana_es_un_cierre_normal(self):
        self.e.escribe_info(self.e.pid_muerto(), 8765)
        for _ in range(3):
            _, out = self.e.correr()
        self.hay("cerrada (normal)", out)
        self.assertEqual(self.e.llamadas_a("open"), [])

    def test_maximo_tres_reaperturas_por_hora(self):
        self.caida_con_ventana()
        os.makedirs(os.path.join(self.e.base, ".vigilante"))
        with open(os.path.join(self.e.base, ".vigilante", "relanzadas"), "w") as f:
            f.write("".join("%d\n" % (time.time() - 60 * i) for i in (1, 2, 3)))
        self.e.correr()
        self.e.correr()
        self.assertEqual(self.e.llamadas_a("open"), [])
        self.hay("no la reabro más", self.e.registro())
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_si_el_programa_sigue_en_la_lista_de_procesos_no_se_reabre(self):
        self.caida_con_ventana()
        self.e.falso("servidor-falso")
        for _ in range(3):
            self.e.correr()
        self.assertEqual(self.e.llamadas_a("open"), [])

    def test_colgada_con_ventana_se_cierra_y_se_reabre_en_el_mismo_puerto(self):
        srv = self.e.falso("servidor-falso")
        self.e.escribe_info(srv.pid, puerto_cerrado())
        self.e.falso("ventana-falsa")
        _, out = self.e.correr()
        self.hay("Cabra Beats no responde (1)", self.e.registro())
        self.assertIsNone(srv.poll(), "a la primera no se toca")
        self.e.correr()
        self.assertTrue(self.murio(srv), "a la segunda se cierra")
        abre = self.e.llamadas_a("open")
        self.assertEqual(len(abre), 1)
        self.assertIn("CB_NO_VENTANA=1", abre[0])
        self.assertTrue(any(a.startswith("CB_PUERTO=") for a in abre[0]))

    def test_colgada_pero_trabajando_no_se_cierra(self):
        srv = self.e.falso("servidor-falso")
        self.e.escribe_info(srv.pid, puerto_cerrado())
        self.e.falso("ventana-falsa")
        with open(self.e.logapp, "w") as f:
            f.write("creando una canción\n")
        for _ in range(3):
            self.e.correr()
        self.assertIsNone(srv.poll())
        self.assertEqual(self.e.llamadas_a("open"), [])

    def test_colgada_sin_ventana_se_cierra_y_avisa(self):
        srv = self.e.falso("servidor-falso")
        self.e.escribe_info(srv.pid, puerto_cerrado())
        self.e.correr()
        self.e.correr()
        self.assertTrue(self.murio(srv))
        self.hay("Ábrela desde el Dock", self.e.registro())
        self.assertEqual(self.e.llamadas_a("open"), [])
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_si_la_aplicacion_no_existe_lo_dice_y_no_miente(self):
        self.caida_con_ventana()
        falta = os.path.join(self.e.tmp, "No existe.app")
        self.e.correr(VIG_APPCB=falta)
        self.e.correr(VIG_APPCB=falta)
        reg = self.e.registro()
        self.hay("No encuentro", reg)
        self.no_hay("reabierta sola", reg)
        self.assertEqual(self.e.llamadas_a("open"), [])
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_si_open_falla_lo_dice_y_no_miente(self):
        self.caida_con_ventana()
        self.e.devolver("open", 1)
        self.e.correr()
        self.e.correr()
        reg = self.e.registro()
        self.hay("No he podido reabrir Cabra Beats (open falló)", reg)
        self.no_hay("reabierta sola", reg)


class PuertaYDiscos(Base):
    def test_puerta_ia_se_reinicia_a_la_segunda(self):
        self.e.correr(VIG_OLLAMA=self.e.cerrado)
        self.assertEqual(self.e.llamadas_a("launchctl"), [])
        self.e.correr(VIG_OLLAMA=self.e.cerrado)
        self.assertEqual(self.e.llamadas_a("launchctl"), [["kickstart", "-k", "gui/%d/es.islandcrew.puerta-ia" % os.getuid()]])
        self.hay("Puerta IA reiniciada", self.e.registro())

    def test_disco_t5_ausente_se_anota_y_se_avisa_una_vez(self):
        falta = os.path.join(self.e.tmp, "no-hay-t5")
        self.e.correr(VIG_T5=falta)
        self.e.correr(VIG_T5=falta)
        self.assertEqual(self.e.registro().count("Falta el disco T5 EVO"), 1, "el registro no se llena con lo mismo cada 2 minutos")
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_poco_disco_avisa_pero_no_apaga_nada(self):
        motor = self.e.falso("motor-falso")
        self.e.falso("servidor-falso")
        self.e.correr(VIG_LIB="4.0", VIG_ACE=self.e.servidor({"/health": (200, "{}"), "/v1/stats": (200, '{"running": 0}')}).url)
        self.hay("Disco interno con 4.0 GB libres", self.e.registro())
        self.assertIsNone(motor.poll())
        self.assertEqual(len(self.e.llamadas_a("osascript")), 1)

    def test_pillow_que_falta_se_reinstala(self):
        self.e.correr(VIG_PYTHONS=os.path.join(self.e.tmp, "no-existe"))
        self.assertEqual(self.e.llamadas_a("pip-falso"), [["-m", "pip", "install", "--user", "--break-system-packages", "-q", "Pillow"]])
        self.hay("Ningún Python tiene Pillow", self.e.registro())
        self.hay("Pillow reinstalada", self.e.registro())


def cargar_app():
    spec = importlib.util.spec_from_file_location("cb_app_prueba", APP)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Instalacion(unittest.TestCase):
    """Cómo Cabra Beats instala el vigilante solo (carpetas falsas y un «launchctl» de mentira)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="vigi-inst.")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.a = a = cargar_app()
        a.AQUI = os.path.join(self.tmp, "scripts")
        os.makedirs(os.path.join(a.AQUI, "puerta-ia"))
        shutil.copy(VIG, os.path.join(a.AQUI, "puerta-ia", "vigilante.py"))
        a.VIGI_DIR = os.path.join(self.tmp, "IslandCrewAI", "puerta-ia")
        a.VIGI_PLIST = os.path.join(self.tmp, "LaunchAgents", "es.islandcrew.vigilante.plist")
        self.cargados = set()
        self.llamadas = []

        def falso_sh(cmd, t=20):
            self.llamadas.append(list(cmd))
            if cmd[:2] == ["launchctl", "bootstrap"]:
                self.cargados.add("es.islandcrew.vigilante")
            elif cmd[:2] == ["launchctl", "bootout"]:
                self.cargados.discard("es.islandcrew.vigilante")
            return ""
        a._sh = falso_sh
        a._launchd = lambda: {k: None for k in self.cargados}
        a.python_estable = lambda: "/ruta/falsa/python3"
        self.job = "es.islandcrew.vigilante"

    def test_instalacion_desde_cero_y_sin_repetir(self):
        a = self.a
        self.assertFalse(a.vigilante_al_dia())
        r = a.asegurar_vigilante()
        self.assertIn("actualizado", r)
        self.assertIn("cargado en launchd", r)
        plist = leer(a.VIGI_PLIST)
        self.assertIn("/ruta/falsa/python3", plist)
        self.assertIn(os.path.join(a.VIGI_DIR, "vigilante.py"), plist)
        self.assertNotIn("/bin/bash", plist)
        self.assertIn("<integer>120</integer>", plist)
        self.assertTrue(os.access(os.path.join(a.VIGI_DIR, "vigilante.py"), os.X_OK))
        self.assertTrue(a.vigilante_al_dia())
        n = len(self.llamadas)
        self.assertEqual(a.asegurar_vigilante(), "", "la segunda vez no hace nada")
        self.assertEqual(len(self.llamadas), n)

    def test_cambia_el_trabajo_viejo_de_bash_por_el_de_python(self):
        a = self.a
        os.makedirs(a.VIGI_DIR)
        os.makedirs(os.path.dirname(a.VIGI_PLIST))
        for nombre in ("vigilante.sh", "vigilante.sh.antes"):
            escribir(os.path.join(a.VIGI_DIR, nombre), "#!/bin/bash\n")
        escribir(a.VIGI_PLIST, "<string>/bin/bash</string><string>%s/vigilante.sh</string>" % a.VIGI_DIR)
        self.cargados.add(self.job)
        self.assertFalse(a.vigilante_al_dia())
        r = a.asegurar_vigilante()
        self.assertIn("pasado a Python", r)
        self.assertIn("antiguo", r)
        ordenes = [c[1] for c in self.llamadas if c[0] == "launchctl"]
        self.assertEqual(ordenes, ["bootout", "bootstrap"], "primero se descarga el trabajo viejo y luego se carga el nuevo")
        self.assertIn("/ruta/falsa/python3", leer(a.VIGI_PLIST))
        self.assertFalse(os.path.exists(os.path.join(a.VIGI_DIR, "vigilante.sh")))
        self.assertTrue(os.path.exists(os.path.join(a.VIGI_DIR, "_antiguo", "vigilante.sh")), "el viejo se aparta, no se borra")
        self.assertTrue(a.vigilante_al_dia())

    def test_una_copia_distinta_no_esta_al_dia(self):
        a = self.a
        a.asegurar_vigilante()
        escribir(os.path.join(a.VIGI_DIR, "vigilante.py"), "# cambio\n", "a")
        self.assertFalse(a.vigilante_al_dia())
        self.assertIn("actualizado", a.asegurar_vigilante())
        self.assertTrue(a.vigilante_al_dia())

    def test_ultima_comprobacion(self):
        a = self.a
        self.assertIsNone(a.vigilante_ultima())
        os.makedirs(os.path.join(a.VIGI_DIR, ".vigilante"))
        escribir(os.path.join(a.VIGI_DIR, ".vigilante", "ultima"), "ahora\n")
        self.assertLess(a.vigilante_ultima(), 5)


if __name__ == "__main__":
    unittest.main(verbosity=2)

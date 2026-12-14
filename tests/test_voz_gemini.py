#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas de la voz de Gemini de Cabra Beats (scripts/voz-gemini.py) y de cómo la usa scripts/cabra-beats-app.py.
Caso real que se vigila: Gemini a veces manda el audio como PCM crudo SIN cabecera y con un «tipo» distinto al esperado; ffmpeg no lo abría
y la canción fallaba a media creación («Command ['ffmpeg', …] returned non-zero exit status 1»).
Se ejecutan con:   python3 tests/test_voz_gemini.py        (desde la carpeta del proyecto, en el Mac; hace falta ffmpeg y, para la parte de la app, Pillow)
No tocan nada real: «HOME» y la carpeta de música son temporales; Gemini, el motor de música y Ollama son de mentira. ffmpeg y ffprobe SÍ son los reales."""
import io
import os
import sys
import json
import math
import time
import wave
import base64
import shutil
import struct
import tempfile
import unittest
import subprocess
import urllib.error
import importlib.util
from unittest import mock

sys.dont_write_bytecode = True
RAIZ = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
VOZ = os.path.join(RAIZ, "scripts", "voz-gemini.py")
APP = os.path.join(RAIZ, "scripts", "cabra-beats-app.py")

TMP = tempfile.mkdtemp(prefix="voztest.")
tempfile.tempdir = TMP          # lo que el programa guarda como temporal (carpetas cb-vg-…) también va aquí y se borra al terminar
HOME = os.path.join(TMP, "home")
MUSICA = os.path.join(TMP, "musica")
os.makedirs(HOME)
os.makedirs(MUSICA)
os.environ["HOME"] = HOME
os.environ["MUSICA_DIR"] = MUSICA
os.environ["CABRA_REEXEC"] = "1"
os.environ["CABRA_ARM64"] = "1"
for _n in [n for n in os.environ if n.startswith("GEMINI_API_KEY")]:     # ninguna clave real (ni la principal ni las de respaldo) llega a las pruebas
    os.environ.pop(_n, None)

HAY_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def cargar(ruta, nombre):
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    m = importlib.util.module_from_spec(spec)
    sys.modules[nombre] = m
    spec.loader.exec_module(m)
    return m


VG = cargar(VOZ, "vg_test")
VG._archivos_env = lambda: ()          # los .env reales del proyecto y de la casa del usuario no se leen jamás en las pruebas
try:
    APP_MOD = cargar(APP, "cb_app_voz_test")
    _MOTIVO_APP = ""
except SystemExit as _e:
    APP_MOD = None
    _MOTIVO_APP = "No se puede cargar el programa con este Python: %s" % (_e.code,)

LETRA = "\n".join([
    "[Verse]",
    "Edwin Balzan maestro del fogon",
    "De la tierra venezolana",
    "Hasta las costas de Canarias",
    "El sabor de Balzan no se olvida",
    "Y que viva la cocina entera",
    "[Chorus]",
    "Sazon de abuela en cada plato",
    "Fuego lento y mucho corazon",
])
MIMES_RAROS = ["audio/L16;codec=pcm;rate=24000", "audio/l16;rate=24000", "audio/L16", "audio/pcm", "audio/pcm;rate=24000", "", "audio/x-lo-que-sea", "application/octet-stream"]


def pcm(seg=1.5, ini=0.3, fin=0.3, rate=24000, amp=0.5, f=220.0):
    """PCM crudo de 16 bits, mono: silencio, un tono (hace de «voz») y silencio."""
    sil_i = b"\x00\x00" * int(ini * rate)
    sil_f = b"\x00\x00" * int(fin * rate)
    tono = b"".join(struct.pack("<h", int(amp * 32767 * math.sin(2 * math.pi * f * k / rate))) for k in range(int(seg * rate)))
    return sil_i + tono + sil_f


def mudo(seg=2.0, rate=24000):
    return b"\x00\x00" * int(seg * rate)


def wav_bytes(datos, rate=24000):
    ruta = os.path.join(TMP, "wb.wav")
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(datos)
    with open(ruta, "rb") as f:
        return f.read()


def wav_base(ruta, seg=14, rate=44100):
    """Una base de mentira: estéreo a 44,1 kHz con un tono grave."""
    un_seg = b"".join(struct.pack("<hh", int(0.2 * 32767 * math.sin(2 * math.pi * 110 * k / rate)), int(0.2 * 32767 * math.sin(2 * math.pi * 165 * k / rate))) for k in range(rate))
    with wave.open(ruta, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        for _ in range(seg):
            w.writeframes(un_seg)
    return ruta


def cabecera(ruta):
    with open(ruta, "rb") as f:
        return f.read(4)


class TTSFalso:
    """Sustituye a vg.tts: devuelve lo que diga el guion y, cuando se acaba, un tono bueno en PCM crudo."""

    def __init__(self, guion=(), mime="audio/L16;codec=pcm;rate=24000"):
        self.guion = list(guion)
        self.mime = mime
        self.llamadas = []

    def __call__(self, texto, voz="Puck", dir_="", log=None, cont=None):
        self.llamadas.append(texto)
        if cont is not None:                                  # como el tts de verdad: cada petición que sale se cuenta en la canción
            cont["n"] = cont.get("n", 0) + 1
        if self.guion:
            return self.guion.pop(0)
        return pcm(), self.mime


def limpiar_estado_gemini():
    """Cada prueba empieza sin medidor, sin cuota marcada y sin estrofas guardadas. Seguridad: JAMÁS se toca nada fuera de la carpeta temporal de las pruebas."""
    carpeta = os.path.dirname(VG.CUOTA_F)
    assert carpeta.startswith(TMP), "la prueba iba a tocar una carpeta real: " + carpeta
    for f in (VG.CUOTA_F, VG.USO_F):
        assert f.startswith(TMP), "la prueba iba a tocar un archivo real: " + f
        try:
            os.remove(f)
        except OSError:
            pass
    for f in (os.listdir(carpeta) if os.path.isdir(carpeta) else []):         # el estado de las claves de respaldo (un archivo por clave)
        if f.startswith(("gemini-cuota-", "gemini-uso-")):
            os.remove(os.path.join(carpeta, f))
    VG._MALAS.clear()
    assert VG.CACHE_D.startswith(TMP), "la prueba iba a tocar la carpeta real de voces: " + VG.CACHE_D
    shutil.rmtree(VG.CACHE_D, True)


class RedFalsa:
    """Sustituye a urllib.request.urlopen: una respuesta del guion por cada petición que sale (y apunta a qué modelo iba). Sin guion, el servidor da error 500."""

    def __init__(self, guion):
        self.guion = list(guion)
        self.modelos = []
        self.claves = []         # con qué clave salió cada petición (la cabecera x-goog-api-key)

    def __call__(self, req, timeout=None):
        self.modelos.append(req.full_url.split("/models/")[1].split(":")[0])
        self.claves.append(req.get_header("X-goog-api-key"))
        paso = self.guion.pop(0) if self.guion else ("500",)
        tipo = paso[0]
        if tipo == "ok":
            audio = base64.b64encode(paso[1] if len(paso) > 1 else pcm()).decode()
            return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": audio}}]}}]}).encode())
        if tipo == "429":
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(json.dumps(paso[1]).encode()))
        if tipo == "500":
            raise urllib.error.HTTPError(req.full_url, 500, "Server Error", {}, io.BytesIO(b"{}"))
        if tipo == "400clave":       # lo que contesta Google cuando la clave está mal copiada o revocada
            raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", {}, io.BytesIO(json.dumps({"error": {"code": 400, "message": "API key not valid. Please pass a valid API key.", "status": "INVALID_ARGUMENT", "details": [{"reason": "API_KEY_INVALID"}]}}).encode()))
        if tipo == "red":
            raise urllib.error.URLError("Network is unreachable")
        if tipo == "corta":
            return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/pcm", "data": base64.b64encode(b"\x01\x02" * 100).decode()}}]}}]}).encode())
        if tipo == "sinaudio":
            return io.BytesIO(json.dumps({"candidates": [{"content": {"parts": [{"text": "no hay audio"}]}}]}).encode())
        raise AssertionError("paso desconocido " + tipo)


def cuerpo_429(diaria=True, retry="39118s", tope="15"):
    """Lo que Google contesta de verdad cuando se acaba la cuota gratuita (diaria o por minuto)."""
    q = "GenerateRequestsPerDayPerProjectPerModel-FreeTier" if diaria else "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"
    return {"error": {"code": 429, "message": "You exceeded your current quota, please check your plan and billing details.", "status": "RESOURCE_EXHAUSTED",
                      "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests", "quotaId": q, "quotaDimensions": {"model": "x"}, "quotaValue": tope}]},
                                  {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry}]}}


def error_429(cuerpo):
    return urllib.error.HTTPError("https://x", 429, "Too Many Requests", {}, io.BytesIO(cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode()))


class Medidor(unittest.TestCase):
    """El medidor de peticiones a Gemini y la cuota diaria: cuentan LO QUE SALE DE VERDAD, sin red real (urlopen es de mentira) y sin esperar (sleep también)."""

    def setUp(self):
        limpiar_estado_gemini()
        self._clave = VG.clave
        VG.clave = lambda: "clave-de-prueba"
        self.addCleanup(lambda: setattr(VG, "clave", self._clave))

    def llamar(self, guion, **kw):
        red = RedFalsa(guion)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep") as dormir:
            try:
                r = VG.tts("Hola", "Puck", "", None, **kw)
            except Exception as e:
                r = e
        return r, red, dormir

    def test_lee_el_aviso_de_cuota_diaria_y_el_tope_que_dice_google(self):
        self.assertEqual(VG._info_429(error_429(cuerpo_429(True, "39118s", "15"))), (True, 39118.0, 15))
        self.assertEqual(VG._info_429(error_429(cuerpo_429(False, "28s", "10"))), (False, 28.0, None))
        self.assertEqual(VG._info_429(error_429(b"<html>esto no es json</html>")), (False, None, None))

    def test_una_peticion_buena_se_cuenta(self):
        r, red, _ = self.llamar([("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(len(red.modelos), 1)
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["ok"], m["limite"], m["error"]), (1, 1, 0, 0))
        self.assertEqual(m["modelos"][0]["ok"], 1)

    def test_cuota_diaria_agotada_en_los_cuatro_modelos_se_aprende_y_no_se_vuelve_a_llamar(self):
        r, red, dormir = self.llamar([("429", cuerpo_429())] * 4)
        self.assertIsInstance(r, VG.CuotaAgotada)
        self.assertEqual(sorted(red.modelos), sorted(VG.MODELOS_TTS), "una petición por modelo, ni una más")
        dormir.assert_not_called()
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["limite"], m["ok"], m["libres"]), (4, 4, 0, 0))
        self.assertTrue(all(x["tope"] == 15 for x in m["modelos"]), "se guarda el tope diario que dijo Google")
        self.assertGreater(m["vuelve"], time.time() + 3600)
        r2, red2, _ = self.llamar([("ok",)])                                   # segundo intento: CERO peticiones
        self.assertIsInstance(r2, VG.CuotaAgotada)
        self.assertEqual(red2.modelos, [])
        self.assertEqual(VG.resumen_uso()["total"], 4)
        self.assertIn("DIARIA", str(r2))
        self.assertIn("peticiones contadas hoy: 4", str(r2))

    def test_el_aviso_de_cuota_cabe_entero_en_el_mensaje_de_error_de_la_app(self):
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 40000)
        self.assertLess(len(VG.mensaje_cuota()), 300, "la app corta los errores a 300 caracteres")

    def test_si_un_modelo_esta_agotado_se_usa_otro_y_el_agotado_no_se_vuelve_a_probar(self):
        r, red, _ = self.llamar([("429", cuerpo_429()), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(len(red.modelos), 2)
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["limite"], m["ok"], m["libres"]), (2, 1, 1, 3))
        r, red, _ = self.llamar([("ok",)])
        self.assertEqual(len(red.modelos), 1)
        self.assertNotIn(VG.MODELOS_TTS[0], red.modelos)

    def test_el_limite_por_minuto_espera_lo_que_dice_google_y_no_marca_el_dia_como_agotado(self):
        r, red, dormir = self.llamar([("429", cuerpo_429(False, "28s", "10"))] * 4 + [("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(len(red.modelos), 5)
        dormir.assert_called_once_with(29.0)
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["limite"], m["ok"], m["libres"]), (5, 4, 1, 4))
        self.assertFalse(os.path.exists(VG.CUOTA_F))
        self.assertTrue(all(x["tope"] is None for x in m["modelos"]), "el tope por minuto no es el tope diario")

    def test_sin_conexion_no_se_cuenta_ninguna_peticion(self):
        r, red, _ = self.llamar([("red",)] * 99)
        self.assertIsInstance(r, RuntimeError)
        self.assertNotIsInstance(r, VG.CuotaAgotada)
        self.assertIn("sin conexión", str(r))
        self.assertGreater(len(red.modelos), 0)
        self.assertEqual(VG.resumen_uso()["total"], 0)

    def test_un_error_del_servidor_un_audio_diminuto_o_sin_audio_se_cuentan_como_error(self):
        r, red, _ = self.llamar([("500",), ("corta",), ("sinaudio",), ("ok",)])
        self.assertIsInstance(r, tuple)
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["error"], m["ok"], m["limite"]), (4, 3, 1, 0))

    def test_el_tope_por_cancion_para_en_seco_en_vez_de_gastar_la_cuota(self):
        cont = {"n": 0, "max": 3, "esp": 1}
        r, red, _ = self.llamar([("500",)] * 99, cont=cont)
        self.assertIsInstance(r, RuntimeError)
        self.assertIn("Paro aquí para no gastar tu cuota", str(r))
        self.assertLess(len(str(r)), 300)
        self.assertEqual(len(red.modelos), 3)
        self.assertEqual(cont["n"], 3)
        self.assertEqual(VG.resumen_uso()["total"], 3)

    def test_si_cambia_la_clave_el_estado_y_el_medidor_empiezan_de_cero(self):
        self.llamar([("429", cuerpo_429())] * 4)
        self.assertEqual(VG.resumen_uso()["total"], 4)
        VG.clave = lambda: "otra-clave-distinta"
        self.assertEqual(VG._cuota_leer(), {})
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["libres"]), (0, 4))

    def test_al_cambiar_el_dia_de_google_lo_de_ayer_pasa_al_historial(self):
        self.llamar([("ok",)])
        self.llamar([("ok",)])
        with open(VG.USO_F, encoding="utf8") as f:
            d = json.load(f)
        d["dia"] = VG._dia_de(time.time() - 86400)
        with open(VG.USO_F, "w", encoding="utf8") as f:
            json.dump(d, f)
        m = VG.resumen_uso()
        self.assertEqual(m["total"], 0)
        self.assertEqual(m["ayer"], 2)
        self.assertIn("Ayer: 2 peticiones.", VG.texto_uso())

    def test_el_medidor_aguanta_archivos_rotos(self):
        os.makedirs(os.path.dirname(VG.USO_F), exist_ok=True)
        raro = json.dumps({"clave": VG._huella_clave(), "dia": VG._dia_de(time.time()), "modelos": {"x": 5}, "limites": [], "historial": 3})
        for basura in ("", "no es json", "[]", '{"clave": 1}', raro):
            with open(VG.USO_F, "w", encoding="utf8") as f:
                f.write(basura)
            self.assertEqual(VG.resumen_uso()["total"], 0, basura)
            VG._uso_sumar(VG.MODELOS_TTS[0], "ok")
            self.assertEqual(VG.resumen_uso()["ok"], 1, basura)

    def test_el_texto_del_medidor_cuenta_lo_que_paso(self):
        self.assertIn("Hoy no se ha hecho ninguna petición a Gemini.", VG.texto_uso())
        self.assertIn("Modelos con cuota: 4 de 4.", VG.texto_uso())
        self.llamar([("429", cuerpo_429())] * 4)
        t = VG.texto_uso()
        self.assertIn("Hoy 4 peticiones a Gemini (grabaron voz: 0 · rechazadas por el límite: 4 · con error: 0).", t)
        self.assertIn("grabadas 0 · rechazadas 1 · con error 0", t)
        self.assertIn("AGOTADA", t)
        self.assertIn("tope diario de Google: 15", t)
        self.assertIn("El medidor empezó a contar hoy", t)
        self.assertEqual(len(VG.texto_uso(sep=" · ").splitlines()), 1, "en una sola línea para el panel")

    def test_la_hora_en_que_empezo_a_contar_el_medidor_se_queda_fija(self):
        """Antes, sin peticiones todavía, la hora de inicio era siempre «ahora» y cambiaba en cada lectura (y en cada reinicio de la app)."""
        self.assertFalse(os.path.exists(VG.USO_F))
        a = VG.resumen_uso()["desde"]
        self.assertTrue(os.path.exists(VG.USO_F), "la primera vez que se mira, el medidor apunta desde cuándo cuenta")
        time.sleep(0.05)
        b = VG.resumen_uso()["desde"]
        self.assertEqual(a, b)
        self.llamar([("ok",)])
        self.assertEqual(VG.resumen_uso()["desde"], a, "contar peticiones no mueve la hora de inicio")
        with open(VG.USO_F, encoding="utf8") as f:
            self.assertNotIn("clave-de-prueba", f.read(), "solo se guarda la huella de la clave, nunca la clave")

    def test_sin_clave_el_medidor_lo_dice(self):
        VG.clave = lambda: ""
        self.assertIn("Sin clave de Gemini", VG.texto_uso())

    def test_sin_cuota_dice_cuando_vuelve_y_no_estorba_si_queda_algun_modelo(self):
        self.assertIsNone(VG.sin_cuota())
        VG._cuota_marcar(VG.MODELOS_TTS[0], time.time() + 5000)
        self.assertIsNone(VG.sin_cuota(), "queda algún modelo con cuota")
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        self.assertIn("DIARIA", VG.sin_cuota(None))
        self.assertIn("DIARIA", VG.sin_cuota(LETRA, "Puck", None, "es"), "sin estrofas guardadas no hay nada que aprovechar")


class VariasClaves(unittest.TestCase):
    """Varias claves de Gemini (cada una de un proyecto de Google distinto, porque el límite gratuito es por proyecto): cuando a una se le agota un modelo la voz pasa sola
    a la siguiente clave con ese mismo modelo; el estado y el medidor son de cada clave. Sin red real (urlopen de mentira) y sin esperar (sleep también)."""
    K1, K2, K3 = "clave-de-prueba", "clave-dos", "clave-tres"

    def setUp(self):
        limpiar_estado_gemini()
        self._entorno = []
        self._clave = VG.clave
        VG.clave = lambda: self.K1
        self.addCleanup(self._restaurar)

    def _restaurar(self):
        VG.clave = self._clave
        VG._archivos_env = lambda: ()
        for n in self._entorno:
            os.environ.pop(n, None)

    def con(self, **env):
        for n, v in env.items():
            os.environ[n] = v
            self._entorno.append(n)

    def llamar(self, guion, log=None, **kw):
        red = RedFalsa(guion)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep") as dormir:
            try:
                r = VG.tts("Hola", "Puck", "", log, **kw)
            except Exception as e:
                r = e
        return r, red, dormir

    M1, M2, M3, M4 = VG.MODELOS_TTS

    # ---------- de dónde salen las claves ----------
    def test_las_claves_salen_del_entorno_y_de_los_archivos_en_orden_y_sin_repetir(self):
        d = tempfile.mkdtemp(prefix="env.", dir=TMP)
        f1, f2 = os.path.join(d, ".env.local"), os.path.join(d, ".env")
        with open(f1, "w", encoding="utf8") as f:
            f.write('GEMINI_API_KEY_4="cuatro"   \nexport GEMINI_API_KEY_5=cinco # un comentario\nOTRA_COSA=1\nGEMINI_API_KEY_8=\n')
        with open(f2, "w", encoding="utf8") as f:
            f.write("GEMINI_API_KEY_4=otra-cuatro\nGEMINI_API_KEY_6=seis\nGEMINI_API_KEYS=siete, ocho ;nueve\n")
        VG._archivos_env = lambda: (f1, f2)
        self.con(GEMINI_API_KEY_3="tres", GEMINI_API_KEY_2="dos")
        self.assertEqual(VG.claves(), [self.K1, "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve"])
        self.con(GEMINI_API_KEY_4="del-entorno", GEMINI_API_KEY_9=self.K1)       # el entorno manda sobre los archivos; una clave repetida no cuenta dos veces
        self.assertEqual(VG.claves()[:5], [self.K1, "dos", "tres", "del-entorno", "cinco"])
        self.assertEqual(len(VG.claves()), len(set(VG.claves())))

    def test_la_clave_principal_sale_de_GEMINI_API_KEY_en_el_entorno_o_en_los_archivos(self):
        VG.clave = self._clave
        self.assertEqual(VG.clave(), "")
        d = tempfile.mkdtemp(prefix="env.", dir=TMP)
        f = os.path.join(d, ".env")
        with open(f, "w", encoding="utf8") as fh:
            fh.write("GEMINI_API_KEY='de-archivo'\n")
        VG._archivos_env = lambda: (f,)
        self.assertEqual(VG.clave(), "de-archivo")
        self.con(GEMINI_API_KEY="del-entorno")
        self.assertEqual(VG.clave(), "del-entorno")
        self.assertEqual(VG.claves(), ["del-entorno"])

    def test_solo_con_una_clave_de_respaldo_la_voz_sigue_disponible(self):
        VG.clave = lambda: ""
        self.con(GEMINI_API_KEY_2=self.K2)
        self.assertEqual(VG.claves(), [self.K2])
        self.assertTrue(VG.resumen_uso()["clave"])
        r, red, _ = self.llamar([("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.claves, [self.K2])

    def test_con_una_sola_clave_nada_cambia(self):
        self.assertEqual(VG.claves(), [self.K1])
        m = VG.resumen_uso()
        self.assertEqual((m["claves"], len(m["por_clave"])), (1, 1))
        self.assertNotIn("Tienes", VG.texto_uso())

    # ---------- el estado de cada clave ----------
    def test_la_clave_principal_usa_los_archivos_de_siempre_y_cada_clave_de_respaldo_el_suyo(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        VG._cuota_marcar(self.M1, time.time() + 5000, self.K1)
        VG._cuota_marcar(self.M2, time.time() + 5000, self.K2)
        VG._uso_sumar(self.M3, "ok", None, self.K2)
        self.assertTrue(os.path.exists(VG.CUOTA_F))
        extras = [f for f in os.listdir(os.path.dirname(VG.CUOTA_F)) if f.startswith(("gemini-cuota-", "gemini-uso-"))]
        self.assertEqual(len(extras), 2)
        self.assertEqual(list(VG._cuota_leer(self.K1)), [self.M1])
        self.assertEqual(list(VG._cuota_leer(self.K2)), [self.M2])
        self.assertEqual(list(VG._cuota_leer()), [self.M1], "sin decir la clave es la principal")
        for f in os.listdir(os.path.dirname(VG.CUOTA_F)):                          # la clave en sí no se guarda en ningún archivo, solo su huella
            if not (f.startswith("gemini-") and f.endswith(".json")):
                continue
            with open(os.path.join(os.path.dirname(VG.CUOTA_F), f), encoding="utf8") as fh:
                dato = fh.read()
            for k in (self.K1, self.K2):
                self.assertNotIn(k, dato, f)

    def test_si_cambia_una_clave_de_respaldo_su_estado_empieza_de_cero(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        VG._cuota_marcar(self.M1, time.time() + 5000, self.K2)
        self.assertEqual(len(VG._cuota_leer(self.K2)), 1)
        self.assertEqual(VG._cuota_leer(self.K3), {})

    # ---------- la rotación ----------
    def test_si_la_primera_clave_agota_el_modelo_se_sigue_con_la_segunda_con_el_mismo_modelo(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        r, red, dormir = self.llamar([("429", cuerpo_429()), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.claves, [self.K1, self.K2])
        self.assertEqual(red.modelos, [self.M1, self.M1], "la voz sale con el MEJOR modelo mientras alguna clave lo tenga")
        dormir.assert_not_called()
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["limite"], m["ok"], m["libres"]), (2, 1, 1, 4))
        self.assertIsNone(m["modelos"][0]["agotado_hasta"], "el modelo sigue con cuota en la clave 2")
        self.assertEqual([(x["n"], x["total"], x["libres"]) for x in m["por_clave"]], [(1, 1, 3), (2, 1, 4)])
        r, red, _ = self.llamar([("ok",)])                                          # la siguiente estrofa ya no pierde una petición con la clave agotada
        self.assertEqual((red.claves, red.modelos), ([self.K2], [self.M1]))

    def test_si_ninguna_clave_tiene_ese_modelo_se_pasa_al_siguiente_modelo(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        r, red, _ = self.llamar([("429", cuerpo_429()), ("429", cuerpo_429()), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.modelos, [self.M1, self.M1, self.M2])
        self.assertEqual(red.claves, [self.K1, self.K2, self.K1])
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["libres"]), (3, 3))
        self.assertIsNotNone(m["modelos"][0]["agotado_hasta"])

    def test_cuota_diaria_agotada_en_todas_las_claves_y_modelos_avisa_sin_esperar_ni_repetir(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        r, red, dormir = self.llamar([("429", cuerpo_429())] * 8)
        self.assertIsInstance(r, VG.CuotaAgotada)
        self.assertEqual(len(red.modelos), 8, "una petición por clave y modelo, ni una más")
        dormir.assert_not_called()
        self.assertIn("en tus 2 claves", str(r))
        self.assertLess(len(str(r)), 300, "la app corta los errores a 300 caracteres")
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["libres"]), (8, 0))
        self.assertGreater(m["vuelve"], time.time() + 3600)
        r2, red2, _ = self.llamar([("ok",)])
        self.assertIsInstance(r2, VG.CuotaAgotada)
        self.assertEqual(red2.modelos, [])
        self.assertIn("en tus 2 claves", VG.sin_cuota())

    def test_con_una_clave_con_cuota_la_cuota_diaria_no_esta_agotada(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000, self.K1)
        self.assertIsNone(VG.sin_cuota(), "la clave 2 aún puede")
        self.assertEqual(VG.resumen_uso()["libres"], 4)
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000, self.K2)
        self.assertIn("DIARIA", VG.sin_cuota())
        self.assertEqual(VG.resumen_uso()["libres"], 0)

    def test_el_limite_por_minuto_de_una_clave_pasa_a_la_otra_sin_esperar(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        r, red, dormir = self.llamar([("429", cuerpo_429(False, "28s", "10")), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.claves, [self.K1, self.K2])
        dormir.assert_not_called()
        self.assertFalse(os.path.exists(VG.CUOTA_F), "el límite por minuto no marca el día como agotado")

    def test_en_una_cancion_la_clave_frenada_por_minuto_se_prueba_la_ultima_y_se_avisa_del_cambio(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        cont = {"n": 0, "max": 99, "esp": 5}
        mensajes = []
        self.llamar([("429", cuerpo_429(False, "28s", "10")), ("ok",)], log=mensajes.append, cont=cont)
        self.assertEqual((cont["n"], cont["k"]), (2, 2))
        r, red, _ = self.llamar([("ok",)], log=mensajes.append, cont=cont)
        self.assertEqual((red.claves, red.modelos), ([self.K2], [self.M1]), "la clave frenada no se vuelve a probar la primera: ni una petición perdida")
        self.assertEqual(mensajes, [])
        r, red, _ = self.llamar([("429", cuerpo_429()), ("ok",)], log=mensajes.append, cont=cont)   # ahora a la clave 2 se le acaba la cuota diaria de ese modelo
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.claves, [self.K2, self.K1])
        self.assertEqual(len(mensajes), 1)
        self.assertIn("clave 2", mensajes[0])
        self.assertIn("clave 1", mensajes[0])
        for k in (self.K1, self.K2):
            self.assertNotIn(k, mensajes[0], "nunca se escribe la clave en los mensajes")

    def test_el_tope_por_cancion_cuenta_las_peticiones_de_todas_las_claves(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        cont = {"n": 0, "max": 3, "esp": 1}
        r, red, _ = self.llamar([("500",)] * 99, cont=cont)
        self.assertIsInstance(r, VG.VozNoDisponible)
        self.assertIn("Paro aquí para no gastar tu cuota", str(r))
        self.assertEqual((len(red.modelos), cont["n"]), (3, 3))

    # ---------- claves que Google no acepta ----------
    def test_una_clave_que_google_rechaza_se_deja_de_probar_y_la_otra_sigue(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        r, red, dormir = self.llamar([("400clave",), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertEqual(red.claves, [self.K1, self.K2])
        dormir.assert_not_called()
        r2, red2, _ = self.llamar([("ok",)])
        self.assertEqual(red2.claves, [self.K2], "la clave rechazada ya no gasta ni una petición más")
        m = VG.resumen_uso()
        self.assertTrue(m["por_clave"][0]["mala"])
        self.assertFalse(m["por_clave"][1]["mala"])
        self.assertIn("Google no la acepta", VG.texto_uso())

    def test_si_google_rechaza_la_unica_clave_el_error_es_claro_y_no_se_espera(self):
        r, red, dormir = self.llamar([("400clave",)] * 9)
        self.assertIsInstance(r, VG.VozNoDisponible)
        self.assertNotIsInstance(r, VG.CuotaAgotada)
        self.assertIn("Google no acepta la clave", str(r))
        self.assertEqual(len(red.modelos), 1, "una sola petición: no se insiste con una clave rechazada")
        dormir.assert_not_called()
        r2, red2, _ = self.llamar([("ok",)])
        self.assertIsInstance(r2, VG.VozNoDisponible)
        self.assertEqual(red2.modelos, [])

    def test_un_error_normal_del_servidor_no_marca_la_clave_como_mala(self):
        r, red, _ = self.llamar([("500",), ("ok",)])
        self.assertIsInstance(r, tuple)
        self.assertFalse(VG.resumen_uso()["por_clave"][0]["mala"])

    # ---------- el medidor con varias claves ----------
    def test_el_medidor_suma_todas_las_claves_y_cuenta_cada_una(self):
        self.con(GEMINI_API_KEY_2=self.K2, GEMINI_API_KEY_3=self.K3)
        self.llamar([("429", cuerpo_429()), ("429", cuerpo_429()), ("ok",)])
        self.llamar([("ok",)])
        m = VG.resumen_uso()
        self.assertEqual((m["claves"], m["total"], m["ok"], m["limite"]), (3, 4, 2, 2))
        self.assertEqual([x["total"] for x in m["por_clave"]], [1, 1, 2])
        t = VG.texto_uso()
        self.assertIn("Hoy 4 peticiones a Gemini (grabaron voz: 2 · rechazadas por el límite: 2 · con error: 0).", t)
        self.assertIn("Tienes 3 claves de Gemini (3 con cuota ahora)", t)
        self.assertIn("· clave 1: 1 petición · con cuota (3 de 4 modelos)", t)
        self.assertIn("· clave 3: 2 peticiones · con cuota (4 de 4 modelos)", t)
        self.assertEqual(len(VG.texto_uso(sep=" · ").splitlines()), 1, "en una sola línea para el panel")

    def test_el_texto_dice_cuando_una_clave_esta_agotada_y_cuando_vuelve(self):
        self.con(GEMINI_API_KEY_2=self.K2)
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000, self.K1)
        t = VG.texto_uso()
        self.assertIn("Tienes 2 claves de Gemini (1 con cuota ahora)", t)
        self.assertIn("· clave 1: 0 peticiones · agotada hasta las ", t)
        self.assertIn("Modelos con cuota: 4 de 4.", t)

    # ---------- tipos de error y avisos ----------
    def test_los_errores_de_voz_se_heredan_unos_de_otros(self):
        self.assertTrue(issubclass(VG.CuotaAgotada, VG.VozNoDisponible))
        self.assertTrue(issubclass(VG.VozNoDisponible, RuntimeError))

    def test_el_aviso_de_respaldo_es_corto_y_dice_por_que(self):
        self.assertIn("se quedó sin cuota gratis", VG.aviso_respaldo(VG.CuotaAgotada("x")))
        self.assertIn("se quedó sin cuota gratis", VG.aviso_respaldo("Se acabó la cuota gratuita DIARIA…"))
        self.assertIn("se quedó sin cuota gratis", VG.aviso_respaldo())
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        self.assertIn("vuelve hacia las", VG.aviso_respaldo())
        self.assertIn("paré para no gastar tu cuota", VG.aviso_respaldo(VG.VozNoDisponible("Paro aquí para no gastar tu cuota: ya van 10 peticiones")))
        self.assertIn("Google no acepta la clave", VG.aviso_respaldo(VG.VozNoDisponible("Google no acepta la clave de Gemini (mal copiada o revocada): revisa GEMINI_API_KEY")))
        self.assertIn("audios que no se oían", VG.aviso_respaldo(VG.VozNoDisponible("Gemini no me dio un audio válido para la estrofa 1 de 3 tras 3 intentos (x)")))
        otro = VG.aviso_respaldo(VG.VozNoDisponible("Gemini no pudo grabar la voz ahora mismo: gemini-x: sin conexión (Network is unreachable)"))
        self.assertIn("sin conexión", otro)
        self.assertNotIn("ahora mismo", otro)
        for e in (VG.CuotaAgotada("x"), VG.VozNoDisponible("y" * 400), "texto"):
            self.assertLess(len(VG.aviso_respaldo(e)), 200)


class Voz(unittest.TestCase):
    def setUp(self):
        if not HAY_FFMPEG:
            self.skipTest("Hace falta ffmpeg y ffprobe")
        limpiar_estado_gemini()
        self.dir = tempfile.mkdtemp(prefix="v.", dir=TMP)
        self._orig = {n: getattr(VG, n) for n in ("tts", "base_sin_voces", "pulso", "clave")}
        VG.clave = lambda: "clave-de-prueba"
        self.addCleanup(self._restaurar)

    def _restaurar(self):
        for n, v in self._orig.items():
            setattr(VG, n, v)

    def ruta(self, nombre):
        return os.path.join(self.dir, nombre)

    # ---------- guardar el audio de Gemini ----------
    def test_pcm_crudo_con_cualquier_tipo_se_vuelve_wav_legible(self):
        datos = pcm()
        for mime in MIMES_RAROS:
            r = self.ruta("raw.wav")
            VG._guardar_wav(datos, mime, r)
            self.assertEqual(cabecera(r), b"RIFF", "tipo %r" % mime)
            self.assertAlmostEqual(VG.duracion(r), 2.1, delta=0.05, msg="tipo %r" % mime)

    def test_la_frecuencia_se_toma_del_tipo_y_si_es_absurda_se_usa_24k(self):
        datos = pcm(seg=1.0, ini=0, fin=0, rate=16000)
        r = self.ruta("r16.wav")
        VG._guardar_wav(datos, "audio/L16;rate=16000", r)
        self.assertAlmostEqual(VG.duracion(r), 1.0, delta=0.05)
        VG._guardar_wav(datos, "audio/L16;rate=7", r)                         # absurda: 24 kHz
        self.assertAlmostEqual(VG.duracion(r), len(datos) / 2 / 24000, delta=0.05)

    def test_un_byte_suelto_al_final_no_rompe_el_wav(self):
        r = self.ruta("impar.wav")
        VG._guardar_wav(pcm() + b"\x01", "audio/pcm", r)
        self.assertAlmostEqual(VG.duracion(r), 2.1, delta=0.05)

    def test_un_wav_con_cabecera_se_guarda_tal_cual(self):
        datos = wav_bytes(pcm())
        r = self.ruta("w.wav")
        VG._guardar_wav(datos, "audio/wav", r)
        with open(r, "rb") as f:
            self.assertEqual(f.read(), datos)

    def test_pcm_que_empieza_como_una_cabecera_de_otro_formato_tambien_se_rescata(self):
        r = self.ruta("falsa.wav")
        for falsa in (b"ID3", b"RIFF", b"OggS", b"fLaC"):
            VG._guardar_wav(falsa + pcm(), "audio/pcm", r)
            self.assertEqual(cabecera(r), b"RIFF")
            self.assertGreater(VG.duracion(r), 1.5)

    def test_un_audio_vacio_da_un_error_claro(self):
        with self.assertRaises(RuntimeError) as c:
            VG._guardar_wav(b"", "audio/pcm", self.ruta("v.wav"))
        self.assertIn("vacío", str(c.exception))

    # ---------- recorte y validación ----------
    def test_recortar_quita_el_silencio_de_los_extremos(self):
        crudo, fin = self.ruta("c.wav"), self.ruta("c_fin.wav")
        VG._guardar_wav(pcm(), "audio/pcm", crudo)
        VG._recortar(crudo, fin)
        self.assertAlmostEqual(VG.duracion(fin), 1.5, delta=0.2)
        self.assertTrue(VG._clip_valido(fin))

    def test_un_clip_mudo_no_rompe_el_recorte_pero_no_vale(self):
        crudo, fin = self.ruta("m.wav"), self.ruta("m_fin.wav")
        VG._guardar_wav(mudo(), "audio/pcm", crudo)
        VG._recortar(crudo, fin)                                               # no debe lanzar
        self.assertFalse(VG._clip_valido(fin))

    def test_un_clip_demasiado_corto_no_vale(self):
        crudo, fin = self.ruta("k.wav"), self.ruta("k_fin.wav")
        VG._guardar_wav(pcm(seg=0.1, ini=0, fin=0), "audio/pcm", crudo)
        VG._recortar(crudo, fin)
        self.assertFalse(VG._clip_valido(fin))

    def test_ffmpeg_con_un_archivo_roto_da_el_motivo_y_no_el_comando(self):
        roto = self.ruta("roto.wav")
        with open(roto, "wb") as f:
            f.write(b"\x00" * 5000)
        with self.assertRaises(RuntimeError) as c:
            VG._ffmpeg(["-i", roto, self.ruta("salida.wav")])
        self.assertIn("ffmpeg no pudo procesar el audio", str(c.exception))
        self.assertNotIn(self.dir, str(c.exception))                           # sin rutas ni el comando entero

    # ---------- preparar (graba la voz estrofa a estrofa) ----------
    def test_preparar_funciona_con_audio_sin_cabecera_de_cualquier_tipo(self):
        for mime in MIMES_RAROS:
            VG.tts = TTSFalso(mime=mime)
            carpeta = self.ruta("p_" + str(abs(hash(mime))))
            plan = VG.preparar(LETRA, "Puck", "Argentine Rioplatense", 92, carpeta, idioma="es")
            self.assertEqual(len(plan["piezas"]), 3, "tipo %r" % mime)
            for p in plan["piezas"]:
                self.assertTrue(VG._clip_valido(p["wav"]), "tipo %r" % mime)

    def test_preparar_pide_otra_toma_si_una_respuesta_llega_muda_o_rota(self):
        mensajes = []
        falso = TTSFalso(guion=[(mudo(), "audio/L16;rate=24000"), (b"\x00" * 3, "audio/L16;rate=24000")])
        VG.tts = falso
        plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("p2"), log=mensajes.append, idioma="es")
        self.assertEqual(len(plan["piezas"]), 3)
        self.assertEqual(len(falso.llamadas), 5, "3 estrofas + 2 tomas repetidas")
        self.assertTrue(any("otra toma" in m for m in mensajes))
        for p in plan["piezas"]:
            self.assertTrue(VG._clip_valido(p["wav"]))

    def test_preparar_se_rinde_con_un_mensaje_claro_tras_tres_tomas_malas(self):
        falso = TTSFalso(guion=[(mudo(), "audio/pcm")] * 9)
        VG.tts = falso
        with self.assertRaises(RuntimeError) as c:
            VG.preparar(LETRA, "Puck", None, 92, self.ruta("p3"), idioma="es")
        self.assertIn("no me dio un audio válido para la estrofa 1 de 3 tras 3 intentos", str(c.exception))
        self.assertIsInstance(c.exception, VG.VozNoDisponible, "la app puede seguir con la voz del motor")
        self.assertEqual(len(falso.llamadas), 3)

    def test_preparar_rellena_el_contador_de_peticiones_aunque_la_voz_falle_a_medias(self):
        VG.tts = TTSFalso()
        cnt = {}
        VG.preparar(LETRA, "Puck", None, 92, self.ruta("n1"), idioma="es", usar_cache=False, contador=cnt)
        self.assertEqual((cnt["n"], cnt["esp"], cnt["max"]), (3, 3, 10))
        falso = TTSFalso()

        def a_medias(texto, voz="Puck", dir_="", log=None, cont=None):
            if len(falso.llamadas) >= 2:
                raise VG.VozNoDisponible("sin conexión")
            return falso(texto, voz, dir_, log, cont)

        VG.tts = a_medias
        cnt2 = {}
        with self.assertRaises(VG.VozNoDisponible):
            VG.preparar(LETRA, "Puck", None, 92, self.ruta("n2"), idioma="es", usar_cache=False, contador=cnt2)
        self.assertEqual(cnt2["n"], 2, "quien llama sabe cuántas peticiones se gastaron aunque falle")

    def test_preparar_no_graba_dos_veces_la_misma_estrofa(self):
        letra = "[Chorus]\nLinea uno del estribillo\nLinea dos del estribillo\n[Verse]\nOtra cosa distinta aqui\n[Chorus]\nLinea uno del estribillo\nLinea dos del estribillo"
        falso = TTSFalso()
        VG.tts = falso
        plan = VG.preparar(letra, "Puck", None, 92, self.ruta("p4"), idioma="es")
        self.assertEqual(len(plan["piezas"]), 3)
        self.assertEqual(len(falso.llamadas), 2)

    # ---------- estrofas ya grabadas: reintentar no gasta cuota ----------
    def wavs_guardados(self):
        return sorted(f for f in (os.listdir(VG.CACHE_D) if os.path.isdir(VG.CACHE_D) else []) if f.endswith(".wav"))

    def test_las_estrofas_grabadas_se_guardan_y_el_siguiente_intento_no_gasta_cuota(self):
        falso = TTSFalso()
        VG.tts = falso
        plan = VG.preparar(LETRA, "Puck", "Argentine Rioplatense", 92, self.ruta("c1"), idioma="es")
        self.assertEqual((len(falso.llamadas), plan["peticiones"], len(plan["tomas_cache"]), plan["reutilizadas"]), (3, 3, 3, 0))
        falso2 = TTSFalso()
        VG.tts = falso2
        plan2 = VG.preparar(LETRA, "Puck", "Argentine Rioplatense", 92, self.ruta("c2"), idioma="es")
        self.assertEqual((falso2.llamadas, plan2["peticiones"], plan2["reutilizadas"]), ([], 0, 3))
        self.assertEqual(len(plan2["piezas"]), 3)
        for p in plan2["piezas"]:
            self.assertTrue(VG._clip_valido(p["wav"]))
        self.assertEqual(plan2["duracion"], plan["duracion"])

    def test_otra_voz_o_otro_acento_o_otra_letra_graban_de_nuevo(self):
        VG.tts = TTSFalso()
        VG.preparar(LETRA, "Puck", "Argentine Rioplatense", 92, self.ruta("d1"), idioma="es")
        for voz, acento, letra in (("Kore", "Argentine Rioplatense", LETRA), ("Puck", "Canarian Spanish", LETRA), ("Puck", "Argentine Rioplatense", LETRA.replace("fogon", "fuego"))):
            falso = TTSFalso()
            VG.tts = falso
            VG.preparar(letra, voz, acento, 92, self.ruta("d2"), idioma="es")
            self.assertGreaterEqual(len(falso.llamadas), 1, (voz, acento))

    def test_si_la_cuota_se_acaba_a_mitad_las_estrofas_ya_grabadas_se_aprovechan_despues(self):
        falso = TTSFalso()

        def a_medias(texto, voz="Puck", dir_="", log=None, cont=None):
            if len(falso.llamadas) >= 2:
                raise VG.CuotaAgotada("sin cuota")
            return falso(texto, voz, dir_, log, cont)

        VG.tts = a_medias
        with self.assertRaises(VG.CuotaAgotada):
            VG.preparar(LETRA, "Puck", None, 92, self.ruta("m1"), idioma="es")
        self.assertEqual(len(falso.llamadas), 2)
        self.assertEqual(len(self.wavs_guardados()), 2, "las dos grabadas quedan guardadas")
        nuevo = TTSFalso()
        VG.tts = nuevo
        plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("m2"), idioma="es")
        self.assertEqual(len(nuevo.llamadas), 1, "solo se graba la que faltaba")
        self.assertEqual(plan["reutilizadas"], 2)

    def test_consumir_borra_las_guardadas_y_sin_cache_se_graba_todo_de_nuevo(self):
        VG.tts = TTSFalso()
        plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("k1"), idioma="es")
        self.assertEqual(len(self.wavs_guardados()), 3)
        VG.consumir(plan)
        self.assertEqual(self.wavs_guardados(), [])
        VG.consumir(plan)                                                      # repetirlo no rompe nada
        VG.consumir(None)
        VG.tts = TTSFalso()
        VG.preparar(LETRA, "Puck", None, 92, self.ruta("k2"), idioma="es")
        falso = TTSFalso()
        VG.tts = falso
        plan3 = VG.preparar(LETRA, "Puck", None, 92, self.ruta("k3"), idioma="es", usar_cache=False)
        self.assertEqual(len(falso.llamadas), 3, "«Rehacer mejor» graba voz nueva")
        self.assertEqual(plan3["tomas_cache"], [])

    def test_una_estrofa_guardada_vieja_o_muda_no_se_reutiliza(self):
        VG.tts = TTSFalso()
        plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("v1"), idioma="es")
        viejo, silencio = plan["tomas_cache"][0], plan["tomas_cache"][1]
        hace_40_h = time.time() - 40 * 3600
        os.utime(viejo, (hace_40_h, hace_40_h))
        with wave.open(silencio, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(mudo())
        falso = TTSFalso()
        VG.tts = falso
        VG.preparar(LETRA, "Puck", None, 92, self.ruta("v2"), idioma="es")
        self.assertEqual(len(falso.llamadas), 2, "la vieja y la muda se graban otra vez; la buena se reutiliza")

    def test_sin_cuota_no_estorba_si_todas_las_estrofas_ya_estan_grabadas(self):
        VG.tts = TTSFalso()
        VG.preparar(LETRA, "Puck", "Argentine Rioplatense", 92, self.ruta("s1"), idioma="es")
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        self.assertIsNone(VG.sin_cuota(LETRA, "Puck", "Argentine Rioplatense", "es"))
        self.assertIn("DIARIA", VG.sin_cuota(LETRA, "Puck", "Argentine Rioplatense", "es", usar_cache=False))
        self.assertIn("DIARIA", VG.sin_cuota(LETRA, "Kore", "Argentine Rioplatense", "es"))
        self.assertIn("DIARIA", VG.sin_cuota(LETRA + "\nUn verso nuevo que no estaba", "Puck", "Argentine Rioplatense", "es"))

    # ---------- el medidor y el tope de la canción con el tts de verdad (red de mentira) ----------
    def test_cada_peticion_queda_en_el_medidor_y_en_la_cancion(self):
        red = RedFalsa([("ok",)] * 3)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep"):
            plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("r1"), idioma="es")
        self.assertEqual((plan["peticiones"], len(red.modelos)), (3, 3))
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["ok"]), (3, 3))

    def test_un_fallo_repetido_no_puede_gastar_mas_del_tope_de_la_cancion(self):
        red = RedFalsa([("500",)] * 99)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep"):
            with self.assertRaises(RuntimeError) as c:
                VG.preparar(LETRA, "Puck", None, 92, self.ruta("b1"), idioma="es")
        self.assertIn("Paro aquí para no gastar tu cuota", str(c.exception))
        self.assertEqual(len(red.modelos), 2 * 3 + 4, "como mucho 2 peticiones por estrofa distinta + 4")
        self.assertEqual(VG.resumen_uso()["error"], 10)

    def test_la_cuota_diaria_agotada_en_plena_cancion_para_y_guarda_lo_grabado(self):
        red = RedFalsa([("ok",), ("ok",)] + [("429", cuerpo_429())] * 4)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep"):
            with self.assertRaises(VG.CuotaAgotada):
                VG.preparar(LETRA, "Puck", None, 92, self.ruta("q1"), idioma="es")
        self.assertEqual(len(self.wavs_guardados()), 2)
        self.assertEqual(len(red.modelos), 2 + 4)
        m = VG.resumen_uso()
        self.assertEqual((m["total"], m["ok"], m["limite"], m["libres"]), (6, 2, 4, 0))

    # ---------- la mezcla final con ffmpeg de verdad ----------
    def test_mezclar_de_verdad_con_el_ffmpeg_instalado(self):
        VG.tts = TTSFalso(mime="audio/l16;rate=24000")
        plan = VG.preparar(LETRA, "Puck", None, 92, self.ruta("p5"), idioma="es")
        VG.base_sin_voces = lambda base, carpeta, py, log=None: base           # sin Demucs (pesado y con descargas)
        VG.pulso = lambda base, bpm, py: (float(bpm), 0.0)                     # sin librosa
        base = wav_base(self.ruta("base.wav"))
        salida = self.ruta("mezcla.wav")
        r = VG.mezclar(plan, base, salida, sys.executable)
        self.assertEqual(r["estrofas"], r["de"])
        self.assertEqual(r["estrofas"], 3)
        self.assertTrue(os.path.isfile(salida))
        self.assertAlmostEqual(VG.duracion(salida), 14.0, delta=1.0)
        self.assertGreater(VG._volumen_max(salida) or -99, -30.0)
        info = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=sample_rate,channels", "-of", "csv=p=0", salida], capture_output=True, text=True).stdout.strip()
        self.assertEqual(info, "44100,2")


@unittest.skipIf(APP_MOD is None, _MOTIVO_APP)
class App(unittest.TestCase):
    def setUp(self):
        if not HAY_FFMPEG:
            self.skipTest("Hace falta ffmpeg y ffprobe")
        app = APP_MOD
        limpiar_estado_gemini()
        for f in os.listdir(app.SALIDA):
            q = os.path.join(app.SALIDA, f)
            shutil.rmtree(q, True) if os.path.isdir(q) else os.remove(q)
        app.ACTIVO["crear"] = None
        self.eventos = []
        self._orig = {n: getattr(app, n) for n in ("t5_ok", "comprobar_antes", "modelo_cargado", "descargar_ollama", "generar_seguro", "caption_final", "liberar_motor_para_mezclar", "pids_motor", "parar_motor", "idioma_cantado")}
        self._orig_cl = {n: getattr(app.cl, n) for n in ("asegurar_acestep", "salida")}
        self._orig_fm = {n: getattr(app.fm, n) for n in ("estadisticas_motor",)}
        self._orig_activo = dict(app.ACTIVO)
        self._orig_vg = {n: getattr(VG, n) for n in ("tts", "clave", "base_sin_voces", "pulso")}
        self._gv = app._GV.get("m")
        app.t5_ok = lambda: True
        app.comprobar_antes = lambda motor_cargado=False: self.eventos.append("guardian")
        app.modelo_cargado = lambda: False
        app.descargar_ollama = lambda: None
        app.caption_final = lambda *a, **k: "caption de prueba"
        app.idioma_cantado = lambda ruta, idioma: (True, [])          # con la voz del motor se escucha la canción para comprobar el idioma: aquí no hay reconocedor de voz
        app.cl.salida = lambda ruta, titulo, estilo, idioma: None
        # nada de lo que toca procesos reales (matar el motor de verdad) se ejecuta en las pruebas
        app.liberar_motor_para_mezclar = lambda j=None: self.eventos.append("liberar") or True
        app.pids_motor = lambda: []
        app.parar_motor = lambda rapido=False: ([], True)

        def motor():
            self.eventos.append("motor")

        def base(pet, etiqueta, j=None):
            self.eventos.append("base")
            ruta = os.path.join(app.SALIDA, "20260101-000000_hiphop_cancion_es.wav")
            wav_base(ruta)
            app.fm.ULTIMA_RUTA = ruta
            return True

        app.cl.asegurar_acestep = motor
        app.generar_seguro = base
        self.base_ok = base
        VG.clave = lambda: "clave-de-prueba"
        VG.base_sin_voces = lambda b, carpeta, py, log=None: b
        VG.pulso = lambda b, bpm, py: (float(bpm), 0.0)
        app._GV["m"] = VG
        self.addCleanup(self._restaurar)

    def _restaurar(self):
        app = APP_MOD
        for n, v in self._orig.items():
            setattr(app, n, v)
        for n, v in self._orig_cl.items():
            setattr(app.cl, n, v)
        for n, v in self._orig_fm.items():
            setattr(app.fm, n, v)
        app.ACTIVO.clear()
        app.ACTIVO.update(self._orig_activo)
        for n, v in self._orig_vg.items():
            setattr(VG, n, v)
        if self._gv is None:
            app._GV.pop("m", None)
        else:
            app._GV["m"] = self._gv

    def tts(self, **kw):
        falso = TTSFalso(**kw)

        def con_evento(texto, voz="Puck", dir_="", log=None, cont=None):
            self.eventos.append("voz")
            return falso(texto, voz, dir_, log, cont)

        VG.tts = con_evento
        return falso

    def crear(self, extra=None):
        app = APP_MOD
        j = app.nuevo_job("crear")
        app.ACTIVO["crear"] = j["id"]
        app.trabajo_crear(j, {"titulo": "Prueba voz", "estilo": "hiphop", "idioma": "es", "letra": LETRA, "voz_motor": "gemini", "voz_gemini": "Puck", "acento": "Argentine Rioplatense", "duracion": 60, **(extra or {})})
        return j

    def test_la_cancion_con_voz_de_gemini_se_crea_entera_aunque_el_audio_llegue_sin_cabecera(self):
        self.tts(mime="audio/l16;rate=24000")
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        lib = APP_MOD.lib_leer()
        self.assertEqual(len(lib), 1)
        final = os.path.join(APP_MOD.SALIDA, lib[0]["archivo"])
        self.assertAlmostEqual(VG.duracion(final), 14.0, delta=1.0)
        self.assertGreater(VG._volumen_max(final) or -99, -30.0)

    def test_primero_se_graba_la_voz_y_solo_despues_se_enciende_el_motor(self):
        self.tts()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        primera_voz = self.eventos.index("voz")
        self.assertEqual(self.eventos[-3:], ["motor", "base", "liberar"], "voz → motor → base → se libera el motor antes de mezclar")
        self.assertLess(primera_voz, self.eventos.index("motor"))
        self.assertEqual(self.eventos.count("motor"), 1)

    def test_si_la_voz_falla_no_se_toca_el_motor_para_liberarlo(self):
        self.tts(guion=[(mudo(), "audio/pcm")] * 9)
        j = self.crear({"respaldo_motor": False})                              # sin voz de respaldo: el fallo de la voz es un fallo de la canción
        self.assertFalse(j["ok"])
        self.assertNotIn("liberar", self.eventos)
        self.assertNotIn("motor", self.eventos, "el motor ni se enciende si la voz no está")

    # ---------- cuota diaria, estrofas guardadas y medidor, dentro del flujo completo de crear una canción ----------
    def wavs_guardados(self):
        return sorted(f for f in (os.listdir(VG.CACHE_D) if os.path.isdir(VG.CACHE_D) else []) if f.endswith(".wav"))

    def test_con_la_cuota_diaria_agotada_se_avisa_al_momento_sin_encender_nada(self):
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        falso = self.tts()
        j = self.crear({"respaldo_motor": False})                              # sin voz de respaldo se avisa al momento
        self.assertFalse(j["ok"])
        self.assertIn("DIARIA", j["msg"])
        self.assertLess(len(j["msg"]), 300, "el aviso llega entero")
        self.assertEqual(self.eventos, [], "ni guardián, ni voz, ni motor: se avisa antes de gastar nada")
        self.assertEqual(falso.llamadas, [])
        self.assertEqual(APP_MOD._reg_leer(), [])

    def test_si_el_motor_falla_despues_de_grabar_la_voz_el_reintento_no_gasta_ni_una_peticion(self):
        app = APP_MOD
        falso = self.tts()
        app.generar_seguro = lambda pet, etiqueta, j=None: False              # el motor falla (disco, memoria…) DESPUÉS de grabar la voz
        j = self.crear()
        self.assertFalse(j["ok"])
        self.assertEqual(len(falso.llamadas), 3)
        self.assertEqual(len(self.wavs_guardados()), 3, "las 3 estrofas quedan guardadas")
        for m in VG.MODELOS_TTS:                                               # y justo ahora se acaba la cuota del día…
            VG._cuota_marcar(m, time.time() + 5000)
        app.generar_seguro = self.base_ok                                      # …pero el motor ya funciona
        falso2 = self.tts()
        j2 = self.crear()
        self.assertTrue(j2["ok"], j2["msg"])
        self.assertEqual(falso2.llamadas, [], "ni una petición nueva: la voz salió de lo ya grabado")
        self.assertIn("ninguna petición nueva", j2["msg"])
        self.assertEqual(self.wavs_guardados(), [], "con la canción ya guardada no quedan estrofas sobrantes")
        self.assertEqual(len(APP_MOD.lib_leer()), 1)

    def test_el_mensaje_final_dice_cuantas_peticiones_gasto_la_cancion(self):
        self.tts()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertIn("Gemini: 3 petición(es) en esta canción", j["msg"])
        self.assertEqual(self.wavs_guardados(), [])

    # ---------- voz de respaldo: si Gemini no puede grabar la voz, la canción sale igual con la voz del propio motor ----------
    def entrada_de_biblioteca(self):
        lib = APP_MOD.lib_leer()
        self.assertEqual(len(lib), 1)
        return lib[0]

    def test_sin_cuota_en_ninguna_clave_la_cancion_sale_con_la_voz_del_motor_y_lo_avisa(self):
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        falso = self.tts()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertEqual(falso.llamadas, [], "ni una petición a Gemini")
        self.assertEqual(self.eventos, ["guardian", "motor", "base"], "sin voz de Gemini: el motor canta y no se mezcla nada")
        self.assertIn("Gemini se quedó sin cuota gratis", j["msg"])
        self.assertIn("voz del propio motor", j["msg"])
        e = self.entrada_de_biblioteca()
        self.assertIn("voz_respaldo", e)
        self.assertEqual(e["ops"]["voz_motor"], "gemini", "se guarda lo que se pidió: «Rehacer mejor» volverá a intentar con Gemini")
        self.assertFalse(APP_MOD.FORZAR_RAP["on"], "con la voz del motor la letra no se fuerza a rap recitado")

    def test_con_la_voz_de_respaldo_el_motor_recibe_la_letra_para_cantarla(self):
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        peticiones = []
        base = self.base_ok

        def espia(pet, etiqueta, j=None):
            peticiones.append(pet)
            return base(pet, etiqueta, j)

        APP_MOD.generar_seguro = espia
        self.tts()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertEqual(len(peticiones), 1)
        self.assertNotEqual(peticiones[0]["lyrics"], "[Instrumental]", "el motor recibe la letra para cantarla")
        self.assertIn("Edwin Balzan", peticiones[0]["lyrics"])

    def test_si_la_voz_de_gemini_funciona_el_motor_recibe_una_base_sin_letra(self):
        peticiones = []
        base = self.base_ok

        def espia(pet, etiqueta, j=None):
            peticiones.append(pet)
            return base(pet, etiqueta, j)

        APP_MOD.generar_seguro = espia
        self.tts()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertEqual(peticiones[0]["lyrics"], "[Instrumental]")
        self.assertNotIn("voz_respaldo", self.entrada_de_biblioteca())
        self.assertNotIn("voz del propio motor", j["msg"])

    def test_si_la_cuota_se_acaba_a_mitad_de_la_voz_la_cancion_sigue_con_la_voz_del_motor(self):
        falso = TTSFalso()

        def a_medias(texto, voz="Puck", dir_="", log=None, cont=None):
            self.eventos.append("voz")
            if len(falso.llamadas) >= 2:
                raise VG.CuotaAgotada("sin cuota")
            return falso(texto, voz, dir_, log, cont)

        VG.tts = a_medias
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertEqual(self.eventos, ["guardian", "voz", "voz", "voz", "motor", "base"], "primero se intenta la voz; al faltar la cuota se enciende el motor y canta él")
        self.assertEqual(len(self.wavs_guardados()), 2, "las dos estrofas ya grabadas quedan guardadas para otro intento")
        self.assertIn("voz del propio motor", j["msg"])
        self.assertIn("Gemini: 2 petición(es) en esta canción", j["msg"])
        self.assertIn("voz_respaldo", self.entrada_de_biblioteca())

    def test_si_gemini_no_responde_ni_con_conexion_la_cancion_sale_con_la_voz_del_motor(self):
        red = RedFalsa([("red",)] * 99)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep"):
            VG.tts = self._orig_vg["tts"]
            j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertIn("sin conexión", j["msg"])
        self.assertIn("voz del propio motor", j["msg"])
        self.assertEqual(self.eventos[-2:], ["motor", "base"])
        self.assertEqual(VG.resumen_uso()["total"], 0, "sin conexión no salió ninguna petición")

    def test_con_la_clave_rechazada_por_google_la_cancion_sale_con_la_voz_del_motor(self):
        red = RedFalsa([("400clave",)] * 9)
        with mock.patch.object(VG.u, "urlopen", red), mock.patch.object(VG.time, "sleep"):
            VG.tts = self._orig_vg["tts"]
            j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertIn("Google no acepta la clave", j["msg"])
        self.assertEqual(len(red.modelos), 1)

    def test_sin_voz_de_respaldo_un_fallo_de_gemini_a_mitad_sigue_siendo_un_error(self):
        falso = TTSFalso()

        def a_medias(texto, voz="Puck", dir_="", log=None, cont=None):
            if len(falso.llamadas) >= 2:
                raise VG.VozNoDisponible("Gemini no pudo grabar la voz ahora mismo: sin conexión")
            return falso(texto, voz, dir_, log, cont)

        VG.tts = a_medias
        j = self.crear({"respaldo_motor": False})
        self.assertFalse(j["ok"])
        self.assertIn("Gemini no pudo grabar la voz", j["msg"])
        self.assertNotIn("motor", self.eventos)

    def test_rehacer_mejor_no_cambia_la_voz_de_gemini_por_la_del_motor(self):
        for m in VG.MODELOS_TTS:
            VG._cuota_marcar(m, time.time() + 5000)
        j = self.crear({"_rehacer": {"archivo": "20260101-000000_hiphop_cancion_es.mp3"}})
        self.assertFalse(j["ok"], "rehacer es mejorar la voz de Gemini: sin Gemini no hay nada que rehacer")
        self.assertIn("DIARIA", j["msg"])
        self.assertEqual(self.eventos, [])

    def test_otro_error_que_no_es_de_gemini_no_se_disfraza_de_voz_de_respaldo(self):
        def explota(*a, **k):
            raise RuntimeError("No hay letra que grabar.")

        original = VG.preparar
        VG.preparar = explota
        self.addCleanup(lambda: setattr(VG, "preparar", original))
        self.tts()
        j = self.crear()
        self.assertFalse(j["ok"])
        self.assertIn("No hay letra que grabar", j["msg"])

    # ---------- liberar la memoria del motor antes de mezclar (la función real, sin matar ningún proceso de verdad) ----------
    def _liberar_real(self, pids, stats, activo=None, parar=None):
        app = APP_MOD
        app.pids_motor = lambda: list(pids)
        app.fm.estadisticas_motor = lambda: stats
        app.ACTIVO.clear()
        app.ACTIVO.update(activo or {})
        llamadas = []

        def falso_parar(rapido=False):
            llamadas.append(1)
            if parar:
                return parar()
            return list(pids), True

        app.parar_motor = falso_parar
        return self._orig["liberar_motor_para_mezclar"](None), llamadas

    def test_liberar_apaga_el_motor_si_nadie_lo_usa(self):
        ok, llamadas = self._liberar_real([123], {"running": 0, "queued": 0})
        self.assertTrue(ok)
        self.assertEqual(len(llamadas), 1)

    def test_liberar_no_toca_el_motor_si_esta_trabajando_para_otro(self):
        ok, llamadas = self._liberar_real([123], {"running": 1, "queued": 0})
        self.assertFalse(ok)
        self.assertEqual(llamadas, [])
        ok, llamadas = self._liberar_real([123], {"running": 0, "queued": 2})
        self.assertFalse(ok)
        self.assertEqual(llamadas, [])

    def test_liberar_no_toca_el_motor_si_hay_una_mejora_o_un_reinicio_en_marcha(self):
        for clave in ("mejorar", "sistema"):
            ok, llamadas = self._liberar_real([123], {"running": 0, "queued": 0}, activo={clave: "x"})
            self.assertFalse(ok, clave)
            self.assertEqual(llamadas, [], clave)

    def test_liberar_sin_motor_encendido_no_hace_nada(self):
        ok, llamadas = self._liberar_real([], {"running": 0, "queued": 0})
        self.assertFalse(ok)
        self.assertEqual(llamadas, [])

    def test_liberar_nunca_rompe_la_cancion_aunque_el_cierre_falle(self):
        def explota():
            raise OSError("no se deja cerrar")

        ok, llamadas = self._liberar_real([123], {"running": 0, "queued": 0}, parar=explota)
        self.assertFalse(ok)
        self.assertEqual(len(llamadas), 1)
        ok, _ = self._liberar_real([123], {"running": 0, "queued": 0}, parar=lambda: ([123], False))
        self.assertFalse(ok, "si sigue vivo, se informa y se sigue adelante")

    def test_si_la_voz_falla_el_motor_ni_se_enciende(self):
        self.tts(guion=[(mudo(), "audio/pcm")] * 9)
        j = self.crear({"respaldo_motor": False})                              # sin voz de respaldo, una voz que no sirve es un fallo de la canción
        self.assertFalse(j["ok"])
        self.assertIn("no me dio un audio válido", j["msg"])
        self.assertNotIn("motor", self.eventos)
        self.assertNotIn("base", self.eventos)
        self.assertEqual(APP_MOD.lib_leer(), [])
        self.assertEqual(APP_MOD._reg_leer(), [], "un intento fallido no gasta la letra")

    def test_con_voz_de_respaldo_una_voz_que_no_sirve_deja_la_cancion_con_la_voz_del_motor(self):
        falso = self.tts(guion=[(mudo(), "audio/pcm")] * 9)
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        self.assertEqual(len(falso.llamadas), 3, "tres tomas de la primera estrofa y se rinde")
        self.assertIn("Gemini devolvió audios que no se oían", j["msg"])
        self.assertIn("voz del propio motor", j["msg"])
        self.assertIn("Gemini: 3 petición(es) en esta canción", j["msg"])
        self.assertEqual(self.eventos[-2:], ["motor", "base"])
        self.assertEqual(len(APP_MOD.lib_leer()), 1)
        self.assertEqual(len(APP_MOD._reg_leer()), 1, "la canción ya está hecha: ahora sí se gasta la letra")

    def test_un_error_de_ffmpeg_se_ve_sin_el_comando_ni_las_rutas(self):
        e = subprocess.CalledProcessError(1, ["ffmpeg", "-y", "-i", "/var/folders/xx/cb-vg-1/c13_raw.wav"], stderr=b"Error opening input\nInvalid data found when processing input\n")
        m = APP_MOD.msg_error(e)
        self.assertIn("Falló un paso de audio (ffmpeg, código 1)", m)
        self.assertIn("Invalid data found when processing input", m)
        self.assertNotIn("/var/folders", m)
        m2 = APP_MOD.msg_error(subprocess.CalledProcessError(2, "ffmpeg -i x"))
        self.assertIn("Falló un paso de audio (ffmpeg, código 2)", m2)
        self.assertNotIn(" -i ", m2)


@unittest.skipIf(APP_MOD is None, _MOTIVO_APP)
class GuardianDisco(unittest.TestCase):
    """La cuenta de disco del guardián (antes de encender el motor) es la MISMA que enseñan el panel «Sistema» y la página.
    Caso real: el panel decía «mínimo 6 GB» y el botón Crear exigía 7: con 6,9 GB libres te rechazaba sin que nada lo explicara."""

    def setUp(self):
        app = APP_MOD
        self._orig = {n: getattr(app, n) for n in ("recursos", "apps_pesadas")}
        app.apps_pesadas = lambda n=6: []
        self.addCleanup(self._restaurar)
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CB_SIN_GUARDIA", None)

    def _restaurar(self):
        for n, v in self._orig.items():
            setattr(APP_MOD, n, v)

    def con(self, disco, mem, presion=1):
        APP_MOD.recursos = lambda: {"disco": disco, "presion": presion, "mem_libre": mem, "mem_total": 17.2, "swap_total": 0.0, "swap_usado": 0.0}

    def test_lo_que_hace_falta_depende_de_la_memoria_libre(self):
        app = APP_MOD
        self.con(7.0, 7.0)
        self.assertAlmostEqual(app.disco_necesario()[0], app.MOTOR_GB - 7.0 + app.MARGEN_DISCO_GB, msg="lo que no cabe en la RAM + el colchón")
        self.con(7.0, 2.0)
        self.assertAlmostEqual(app.disco_necesario()[0], app.MOTOR_GB - 2.0 + app.MARGEN_DISCO_GB)
        self.con(7.0, 99.0)
        self.assertAlmostEqual(app.disco_necesario()[0], app.DISCO_MIN_GB, msg="con memoria de sobra se queda el mínimo")
        self.assertAlmostEqual(app.disco_necesario(motor_cargado=True)[0], app.DISCO_MIN_GB, msg="con el motor ya cargado no hay que volcar nada nuevo")

    def test_con_69_gb_y_7_de_memoria_libre_el_motor_se_enciende(self):
        self.con(6.9, 7.0)
        APP_MOD.comprobar_antes()          # no lanza nada: es el caso que antes se rechazaba

    def test_con_64_gb_no_se_enciende_y_dice_cuanto_hace_falta(self):
        self.con(6.4, 7.0)
        with self.assertRaises(RuntimeError) as c:
            APP_MOD.comprobar_antes()
        self.assertIn("6.4 GB libres", str(c.exception))
        self.assertIn("necesita 6.5 GB", str(c.exception))

    def test_con_mucha_memoria_libre_basta_el_minimo(self):
        self.con(5.9, 14.0)
        with self.assertRaises(RuntimeError):
            APP_MOD.comprobar_antes()
        self.con(6.0, 14.0)
        APP_MOD.comprobar_antes()

    def test_con_el_motor_ya_cargado_solo_cuenta_el_minimo(self):
        self.con(6.2, 1.0)
        APP_MOD.comprobar_antes(motor_cargado=True)
        with self.assertRaises(RuntimeError):
            APP_MOD.comprobar_antes()

    def test_con_la_presion_de_memoria_critica_se_para_aunque_sobre_disco(self):
        self.con(50.0, 7.0, presion=4)
        with self.assertRaises(RuntimeError) as c:
            APP_MOD.comprobar_antes()
        self.assertIn("sin memoria", str(c.exception))

    def test_el_colchon_deja_margen_sobre_el_corte_del_guardian_en_el_peor_caso(self):
        for mem in (0.5, 3.0, 7.0, 9.5, 20.0):
            self.con(0.0, mem)
            hace_falta = APP_MOD.disco_necesario()[0]
            falta = max(0.0, APP_MOD.MOTOR_GB - mem)
            self.assertGreater(hace_falta - falta, APP_MOD.DISCO_CORTE_GB, "aunque TODO lo que no cabe en la RAM se escribiera en el disco, quedaría más que el corte del guardián (mem libre %s)" % mem)


def tearDownModule():
    shutil.rmtree(TMP, True)


if __name__ == "__main__":
    unittest.main(verbosity=1, warnings="ignore")

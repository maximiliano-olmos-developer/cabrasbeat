#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pruebas de las letras repetidas de Cabra Beats (scripts/cabra-beats-app.py).
Regla que se comprueba:
  · Se puede rehacer una canción con la MISMA letra mientras esa letra no esté publicada en YouTube.
  · Una creación que falla (memoria, disco, motor) no «gasta» la letra.
  · Una letra ya publicada en YouTube no se deja repetir ni al crear ni al subir (YouTube puede sancionar el canal).
Se ejecutan con:   python3 tests/test_letras_repetidas.py        (desde la carpeta del proyecto, en el Mac; hace falta Pillow como en la app)
No tocan nada real: «HOME» y la carpeta de música son temporales; el motor de música, Ollama y YouTube son de mentira."""
import os
import sys
import json
import wave
import shutil
import hashlib
import tempfile
import unittest
import importlib.util

sys.dont_write_bytecode = True
RAIZ = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
APP = os.path.join(RAIZ, "scripts", "cabra-beats-app.py")

# El entorno de mentira va ANTES de importar el programa: sus rutas se calculan al importarlo.
TMP = tempfile.mkdtemp(prefix="letrastest.")
HOME = os.path.join(TMP, "home")
MUSICA = os.path.join(TMP, "musica")
os.makedirs(HOME)
os.makedirs(MUSICA)
os.environ["HOME"] = HOME
os.environ["MUSICA_DIR"] = MUSICA
os.environ["CABRA_REEXEC"] = "1"   # sin Pillow no se relanza con otro Python: se salta la prueba
os.environ["CABRA_ARM64"] = "1"    # no se relanza bajo «arch» en Macs Apple


def cargar_app():
    spec = importlib.util.spec_from_file_location("cb_app_test", APP)
    m = importlib.util.module_from_spec(spec)
    sys.modules["cb_app_test"] = m
    try:
        spec.loader.exec_module(m)
    except SystemExit as e:
        raise unittest.SkipTest("No se puede cargar el programa con este Python: %s" % (e.code,))
    return m


try:
    app = cargar_app()
except unittest.SkipTest as _e:
    app = None
    _MOTIVO = str(_e)

LETRA_A = "\n".join([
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
LETRA_OTRA = "\n".join([
    "[Verse]",
    "Camino por la orilla del mar de noche",
    "Las luces del puerto me hablan bajito",
    "Nadie conoce mi nombre en esta ciudad",
    "[Chorus]",
    "Vuelvo a empezar con el viento a favor",
    "Mi barca ligera no teme la tormenta",
])
MOTOR_FALSO = "MOTOR-DE-MENTIRA"


def crear_wav(nombre, relleno=0):
    ruta = os.path.join(app.SALIDA, nombre)
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\x00\x00" * (8000 + relleno))
    return ruta


class YTFalso:
    """Lo mínimo de scripts/youtube-subir.py que usa trabajo_youtube."""

    def __init__(self, carpeta):
        self.REGISTRO = os.path.join(carpeta, "subidas.json")
        self.subidas = []

    def cargar(self, ruta, defecto):
        try:
            with open(ruta, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return defecto

    def guardar_seguro(self, ruta, datos):
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w", encoding="utf-8") as f:
            f.write(json.dumps(datos))

    def huella(self, ruta):
        with open(ruta, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    def estado_permiso(self):
        return "ok"

    def a_video(self, ruta, meta):
        v = ruta[:-4] + "_yt.mp4"
        with open(v, "wb") as f:
            f.write(b"x")
        return v

    def token_valido(self, *a):
        return "tok"

    def con_credito(self, t):
        return t

    def subir(self, v, titulo, desc, tok, publico, programar):
        self.subidas.append(titulo)
        return {"id": "VID%d" % len(self.subidas), "status": {"privacyStatus": "private"}}

    def miniatura_jpg(self, *a):
        return False, "sin portada"


class Base(unittest.TestCase):
    def setUp(self):
        if app is None:
            self.skipTest(_MOTIVO)
        # carpeta de música limpia en cada prueba
        for f in os.listdir(app.SALIDA):
            q = os.path.join(app.SALIDA, f)
            shutil.rmtree(q, True) if os.path.isdir(q) else os.remove(q)
        app.ACTIVO["crear"] = None
        app.ACTIVO["yt"] = None
        # nada de red, motor ni IA de verdad
        self._orig = {n: getattr(app, n) for n in ("t5_ok", "comprobar_antes", "modelo_cargado", "descargar_ollama", "generar_seguro", "idioma_cantado", "caption_final", "yt", "titulo_viral", "descripcion_yt")}
        self._orig_cl = {n: getattr(app.cl, n) for n in ("asegurar_acestep", "salida")}
        self.motor_arranques = []
        app.t5_ok = lambda: True
        app.comprobar_antes = lambda motor_cargado=False: None
        app.modelo_cargado = lambda: False
        app.descargar_ollama = lambda: None
        app.idioma_cantado = lambda ruta, idioma: (True, [])
        app.caption_final = lambda *a, **k: "caption de prueba"
        app.titulo_viral = lambda e: "Titulo viral de prueba"
        app.descripcion_yt = lambda e: "Descripcion de prueba"
        app.cl.salida = lambda ruta, titulo, estilo, idioma: None

        def motor_roto():
            self.motor_arranques.append(1)
            raise SystemExit(MOTOR_FALSO)

        app.cl.asegurar_acestep = motor_roto
        self.addCleanup(self._restaurar)

    def _restaurar(self):
        for n, v in self._orig.items():
            setattr(app, n, v)
        for n, v in self._orig_cl.items():
            setattr(app.cl, n, v)

    # --- ayudas ---
    def crear(self, **p):
        base = {"titulo": "Prueba", "estilo": "pop", "idioma": "es", "letra": LETRA_A, "duracion": 60}
        base.update(p)
        j = app.nuevo_job("crear")
        app.ACTIVO["crear"] = j["id"]
        app.trabajo_crear(j, base)
        return j

    def motor_bueno(self):
        """Un motor de mentira que «compone» un WAV cortito."""
        contador = []
        app.cl.asegurar_acestep = lambda: None

        def generar(pet, etiqueta, j=None):
            contador.append(1)
            app.fm.ULTIMA_RUTA = crear_wav("20260101-00000%d_pop_cancion_es.wav" % len(contador), relleno=len(contador))
            return True

        app.generar_seguro = generar

    def registro(self):
        return app._reg_leer()


class Registro(Base):
    def test_una_letra_usada_pero_sin_publicar_se_detecta_como_usada_y_no_como_publicada(self):
        app.registrar_letra("Chef Edwin Balzan", LETRA_A, "chef.wav")
        self.assertEqual(app.letra_repetida(LETRA_A), "Chef Edwin Balzan")
        self.assertIsNone(app.letra_publicada(LETRA_A))
        self.assertIsNone(app.letra_repetida(LETRA_OTRA))

    def test_al_marcar_publicada_se_protege_y_no_choca_consigo_misma(self):
        app.registrar_letra("Cancion A", LETRA_A, "a.wav")
        app.marcar_letra_publicada("Cancion A", LETRA_A, "a.wav")
        self.assertEqual(app.letra_publicada(LETRA_A), "Cancion A")
        self.assertIsNone(app.letra_publicada(LETRA_A, excepto="a.wav"))      # ella misma (p. ej. su videoclip) no se bloquea
        self.assertEqual(app.letra_publicada(LETRA_A, excepto="b.wav"), "Cancion A")  # otra canción con la misma letra sí
        self.assertIsNone(app.letra_publicada(LETRA_OTRA))

    def test_marcar_publicada_no_marca_a_otra_cancion_sin_subir_con_la_misma_letra(self):
        app.registrar_letra("Cancion A", LETRA_A, "a.wav")
        app.registrar_letra("Cancion B", LETRA_A, "b.wav")
        app.marcar_letra_publicada("Cancion A", LETRA_A, "a.wav")
        marcadas = {x["archivo"]: bool(x.get("youtube")) for x in self.registro()}
        self.assertEqual(marcadas, {"a.wav": True, "b.wav": False})

    def test_una_letra_de_una_cancion_borrada_sigue_protegida_si_estaba_publicada(self):
        app.marcar_letra_publicada("Cancion A", LETRA_A, "a.wav")   # no hay entrada previa ni canción en la biblioteca
        self.assertEqual(app.lib_leer(), [])
        self.assertEqual(app.letra_publicada(LETRA_A), "Cancion A")

    def test_una_cancion_de_la_biblioteca_con_youtube_cuenta_como_publicada(self):
        app.lib_guardar([{"archivo": "a.wav", "titulo": "Cancion A", "letra": LETRA_A, "youtube": {"url": "https://x"}},
                         {"archivo": "b.wav", "titulo": "Cancion B", "letra": LETRA_OTRA, "youtube": None}])
        self.assertEqual(app.letra_publicada(LETRA_A), "Cancion A")
        self.assertIsNone(app.letra_publicada(LETRA_OTRA))

    def test_un_registro_roto_no_tumba_nada(self):
        with open(app.LETRAS_F, "w", encoding="utf-8") as f:
            f.write("{esto no es json")
        self.assertEqual(app._reg_leer(), [])
        self.assertIsNone(app.letra_repetida(LETRA_A))
        app.registrar_letra("Nueva", LETRA_A, "n.wav")
        self.assertEqual(app.letra_repetida(LETRA_A), "Nueva")

    def test_una_letra_instrumental_o_cortisima_no_se_registra_ni_bloquea(self):
        app.registrar_letra("Instrumental", "[Instrumental]", "i.wav")
        app.marcar_letra_publicada("Instrumental", "[Instrumental]", "i.wav")
        self.assertEqual(self.registro(), [])
        self.assertIsNone(app.letra_publicada("[Instrumental]"))


class Crear(Base):
    def test_se_puede_rehacer_la_misma_letra_si_no_esta_en_youtube(self):
        app.registrar_letra("Chef Edwin Balzan", LETRA_A, "chef.wav")     # lo que quedó de aquel intento
        j = self.crear()
        self.assertEqual(j["msg"], MOTOR_FALSO)                            # pasó el control de letras y llegó hasta el motor
        self.assertEqual(self.motor_arranques, [1])

    def test_una_letra_ya_publicada_en_youtube_no_se_repite(self):
        app.marcar_letra_publicada("Chef Edwin Balzan", LETRA_A, "chef.wav")
        j = self.crear()
        self.assertFalse(j["ok"])
        self.assertIn("ya está publicada en YouTube", j["msg"])
        self.assertIn("Chef Edwin Balzan", j["msg"])
        self.assertEqual(self.motor_arranques, [], "no debe ni encender el motor")

    def test_una_letra_publicada_segun_la_biblioteca_tampoco_se_repite(self):
        app.lib_guardar([{"archivo": "a.wav", "titulo": "Cancion A", "letra": LETRA_A, "youtube": {"url": "https://x"}}])
        j = self.crear()
        self.assertIn("ya está publicada en YouTube", j["msg"])
        self.assertEqual(self.motor_arranques, [])

    def test_rehacer_mejor_nunca_se_bloquea_por_la_letra(self):
        app.marcar_letra_publicada("Cancion A", LETRA_A, "a.wav")
        j = self.crear(_rehacer={"archivo": "a.wav"})
        self.assertEqual(j["msg"], MOTOR_FALSO)

    def test_un_intento_que_falla_no_gasta_la_letra(self):
        antes = self.registro()
        j = self.crear()
        self.assertFalse(j["ok"])
        self.assertEqual(self.registro(), antes)
        self.assertIsNone(app.letra_repetida(LETRA_A))
        j2 = self.crear()                                                  # y se puede volver a intentar con la misma letra
        self.assertEqual(j2["msg"], MOTOR_FALSO)

    def test_crear_la_cancion_registra_la_letra_ya_con_la_cancion_guardada(self):
        self.motor_bueno()
        j = self.crear()
        self.assertTrue(j["ok"], j["msg"])
        lib = app.lib_leer()
        self.assertEqual(len(lib), 1)
        reg = self.registro()
        self.assertEqual(len(reg), 1)
        self.assertEqual(reg[0]["archivo"], lib[0]["archivo"])
        self.assertFalse(reg[0].get("youtube"))
        self.assertEqual(app.letra_repetida(LETRA_A), reg[0]["titulo"])

    def test_rehacer_dos_veces_la_misma_letra_deja_dos_canciones_y_avisa(self):
        self.motor_bueno()
        j1 = self.crear()
        self.assertTrue(j1["ok"], j1["msg"])
        self.assertNotIn("ya la habías usado", j1["msg"])
        j2 = self.crear()
        self.assertTrue(j2["ok"], j2["msg"])
        self.assertIn("ya la habías usado en «Prueba»", j2["msg"])
        self.assertIn("sube solo una de las dos", j2["msg"])
        self.assertEqual(len(app.lib_leer()), 2)
        self.assertEqual(len(self.registro()), 2)

    def test_una_letra_distinta_sigue_creandose_normal(self):
        self.motor_bueno()
        app.marcar_letra_publicada("Cancion A", LETRA_A, "a.wav")
        j = self.crear(letra=LETRA_OTRA, titulo="Otra")
        self.assertTrue(j["ok"], j["msg"])
        self.assertNotIn("ya la habías usado", j["msg"])


class Subir(Base):
    def preparar(self, *canciones):
        """canciones = (archivo, titulo, letra). Las deja en disco y en la biblioteca, sin subir."""
        lib = []
        for k, (archivo, titulo, letra) in enumerate(canciones):
            crear_wav(archivo, relleno=10 * (k + 1))   # cada archivo con su propia huella: si no, YouTube-subir lo daría por «ya subido»
            lib.append({"archivo": archivo, "titulo": titulo, "estilo": "Pop", "idioma": "es", "letra": letra, "youtube": None})
        app.lib_guardar(lib)
        self.yt = YTFalso(tempfile.mkdtemp(prefix="yt.", dir=TMP))   # registro de subidas nuevo en cada prueba
        app.yt = lambda: self.yt

    def subir(self, archivo):
        j = app.nuevo_job("youtube")
        app.ACTIVO["yt"] = j["id"]
        app.trabajo_youtube(j, archivo, False)
        return j

    def test_subir_marca_la_letra_como_publicada_y_bloquea_otra_cancion_con_esa_letra(self):
        self.preparar(("a.wav", "Cancion A", LETRA_A), ("b.wav", "Cancion B", LETRA_A))
        ja = self.subir("a.wav")
        self.assertTrue(ja["ok"], ja["msg"])
        self.assertEqual(len(self.yt.subidas), 1)
        marcadas = {x.get("archivo"): bool(x.get("youtube")) for x in self.registro()}
        self.assertEqual(marcadas, {"a.wav": True})
        jb = self.subir("b.wav")
        self.assertFalse(jb["ok"])
        self.assertIn("No la subo", jb["msg"])
        self.assertIn("Cancion A", jb["msg"])
        self.assertEqual(len(self.yt.subidas), 1, "no debe llegar a subir nada")

    def test_la_proteccion_sigue_aunque_se_borre_de_la_biblioteca_la_cancion_publicada(self):
        self.preparar(("a.wav", "Cancion A", LETRA_A), ("b.wav", "Cancion B", LETRA_A))
        self.assertTrue(self.subir("a.wav")["ok"])
        app.lib_guardar([x for x in app.lib_leer() if x["archivo"] != "a.wav"])
        jb = self.subir("b.wav")
        self.assertFalse(jb["ok"])
        self.assertIn("No la subo", jb["msg"])

    def test_una_cancion_no_choca_consigo_misma_al_volver_a_subirla_remasterizada(self):
        self.preparar(("a.wav", "Cancion A", LETRA_A))
        self.assertTrue(self.subir("a.wav")["ok"])
        crear_wav("a.wav", relleno=500)                                    # otra toma del mismo archivo = otra huella
        j2 = self.subir("a.wav")
        self.assertTrue(j2["ok"], j2["msg"])
        self.assertEqual(len(self.yt.subidas), 2)

    def test_subir_canciones_con_letras_distintas_no_se_estorban(self):
        self.preparar(("a.wav", "Cancion A", LETRA_A), ("c.wav", "Cancion C", LETRA_OTRA))
        self.assertTrue(self.subir("a.wav")["ok"])
        jc = self.subir("c.wav")
        self.assertTrue(jc["ok"], jc["msg"])
        self.assertEqual(len(self.yt.subidas), 2)

    def test_una_instrumental_se_sube_sin_mirar_letras(self):
        self.preparar(("i1.wav", "Instrumental 1", "[Instrumental]"), ("i2.wav", "Instrumental 2", "[Instrumental]"))
        self.assertTrue(self.subir("i1.wav")["ok"])
        j2 = self.subir("i2.wav")
        self.assertTrue(j2["ok"], j2["msg"])


def tearDownModule():
    shutil.rmtree(TMP, True)


if __name__ == "__main__":
    unittest.main(verbosity=1, warnings="ignore")   # el programa abre y cierra ficheros al estilo rápido; los avisos de «fichero sin cerrar» no aportan nada aquí

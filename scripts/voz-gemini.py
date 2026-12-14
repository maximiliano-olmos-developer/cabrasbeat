#!/usr/bin/env python3
"""Cabra Beats · Voz de Gemini: rap o recitado con ACENTO REAL (Gemini TTS) sobre la base instrumental del motor de música.
Plan: 1) Gemini lee la letra por estrofas con el acento elegido; 2) el motor de música crea SOLO la base (instrumental) a la duración justa;
3) se detecta el pulso real de la base y cada estrofa se ajusta a compases enteros; 4) mezcla con compresión lateral (la base baja cuando rapea)."""
import os, re, json, base64, time, math, subprocess, shutil, hashlib, datetime, threading, urllib.request as u, urllib.error, tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
MODELOS_TTS = ["gemini-3.8-flash-tts", "gemini-3.8-flash-lite-tts", "gemini-3.1-flash-tts-preview", "gemini-2.5-flash-preview-tts"]
CUOTA_F = os.path.expanduser("~/IslandCrewAI/gemini-cuota.json")   # modelos con la cuota DIARIA gratuita agotada y hasta cuándo (para no gastar peticiones ni tiempo en vano)
USO_F = os.path.expanduser("~/IslandCrewAI/gemini-uso.json")       # MEDIDOR: cada petición real enviada a Gemini, por modelo y por día de Google (grabada / rechazada por límite / con error)
CACHE_D = os.path.expanduser("~/IslandCrewAI/voz-cache")           # estrofas ya grabadas: si un intento falla después (motor, disco…), el siguiente no vuelve a gastar cuota
CACHE_HORAS = 36
VOCES = {  # nombre de Gemini → (descripción, sexo)
    "Puck": ("Alegre y enérgica", "hombre"), "Charon": ("Informativa y firme", "hombre"), "Fenrir": ("Excitable, con garra", "hombre"), "Orus": ("Firme y seria", "hombre"),
    "Algenib": ("Áspera, de calle", "hombre"), "Enceladus": ("Susurrante, íntima", "hombre"), "Kore": ("Firme", "mujer"), "Zephyr": ("Brillante", "mujer"), "Leda": ("Juvenil", "mujer"), "Aoede": ("Ligera, fresca", "mujer"),
}
ACENTO_DIR = {
    "Argentine Rioplatense": "con acento porteño de Buenos Aires (rioplatense: sh en ll e y, s aspirada, entonación porteña, voseo)",
    "Spanish from Spain": "con acento de España (castellano peninsular)", "Canarian Spanish": "con acento canario (seseo, entonación de las islas)",
    "Mexican": "con acento mexicano", "Colombian": "con acento colombiano", "Chilean": "con acento chileno", "Caribbean": "con acento caribeño",
}


MAX_CLAVES = 9


def _archivos_env():
    return (os.path.join(AQUI, "..", ".env.local"), os.path.join(AQUI, "..", ".env"), os.path.expanduser("~/IslandCrewAI/.env"))


def _vars_gemini():
    """{nombre: valor} de las variables de clave de Gemini: GEMINI_API_KEY, GEMINI_API_KEY_2, _3… y GEMINI_API_KEYS (varias separadas por comas).
    El entorno manda sobre los archivos, y .env.local sobre .env sobre ~/IslandCrewAI/.env. Nunca falla: sin archivos, devuelve lo que haya en el entorno."""
    v = {}
    for n, val in os.environ.items():
        if re.fullmatch(r"GEMINI_API_KEY(?:_\d+|S)?", n) and val.strip(): v[n] = val.strip()
    for f in _archivos_env():
        try:
            with open(f, encoding="utf8") as fh:
                for ln in fh:
                    m = re.match(r"^\s*(?:export\s+)?(GEMINI_API_KEY(?:_\d+|S)?)\s*=(.*)$", ln)
                    if not m or m.group(1) in v: continue
                    val = m.group(2).strip()
                    if val[:1] not in ("\"", "'"): val = val.split(" #", 1)[0].strip()      # un comentario al final de la línea no es parte de la clave
                    val = val.strip("\"'")
                    if val: v[m.group(1)] = val
        except OSError: pass
    return v


def clave():
    """La clave principal de Gemini (GEMINI_API_KEY)."""
    return _vars_gemini().get("GEMINI_API_KEY", "")


def claves():
    """Todas las claves de Gemini configuradas, sin repetir y en orden: la principal (clave()), luego GEMINI_API_KEY_2, _3… y las de GEMINI_API_KEYS=a,b,c.
    Google da la cuota gratuita por PROYECTO, no por clave: para que otra clave sirva de algo tiene que ser de otro proyecto de Google."""
    v = _vars_gemini()
    extra = sorted(((int(n.rsplit("_", 1)[1]), val) for n, val in v.items() if re.fullmatch(r"GEMINI_API_KEY_\d+", n)), key=lambda t: t[0])
    out = []
    for k in [clave()] + [val for _, val in extra] + re.split(r"[\s,;]+", v.get("GEMINI_API_KEYS", "")):
        k = (k or "").strip().strip("\"'")
        if k and k not in out: out.append(k)
    return out[:MAX_CLAVES]


LENGUA = {"es": "Spanish", "en": "English", "de": "German", "it": "Italian", "pt": "Portuguese", "fr": "French", "pl": "Polish", "ru": "Russian", "zh": "Mandarin Chinese"}
ACENTO_TTS = {"Argentine Rioplatense": "a strong Buenos Aires porteño (Rioplatense) accent: 'sh' sound for ll and y, aspirated s", "Spanish from Spain": "a Castilian accent from Spain",
              "Canarian Spanish": "a Canary Islands accent (seseo, island intonation)", "Mexican": "a Mexican accent", "Colombian": "a Colombian accent", "Chilean": "a Chilean accent", "Caribbean": "a Caribbean Spanish accent",
              "German": "a native German accent from Germany", "British": "a native British English accent", "American": "a native American English accent", "Italian": "a native Italian accent from Italy",
              "French": "a native French accent from France", "Brazilian Portuguese": "a native Brazilian Portuguese accent", "European Portuguese from Portugal": "a native European Portuguese accent from Portugal"}
ACENTO_LENGUA = {"German": "de", "British": "en", "American": "en", "Italian": "it", "French": "fr", "Brazilian Portuguese": "pt", "European Portuguese from Portugal": "pt"}


def direccion(acento, rap=True, idioma=None):
    """Indicación de interpretación EN INGLÉS (Gemini la sigue mejor) y atada al idioma de la letra: nunca cambia de idioma."""
    idioma = idioma or ACENTO_LENGUA.get(acento or "", "es"); L = LENGUA.get(idioma, idioma)
    acc = ACENTO_TTS.get(acento or "")
    if acc and ACENTO_LENGUA.get(acento or "", "es") != idioma: acc = ""      # un acento de otra lengua confundiría la voz
    modo = "Rap this text like a professional rapper" if rap else "Recite this text rhythmically like spoken word over a beat"
    return (f"{modo}, performing it ONLY in {L} with native {L} pronunciation" + (f" and {acc}" if acc else "")
            + f". Read every word exactly as written, never translate, never switch to another language, never read these instructions aloud. Tight rhythmic flow, confident attitude, no long pauses.")


class VozNoDisponible(RuntimeError):
    """Gemini no puede grabar la voz AHORA (sin cuota, sin conexión, errores del servidor, audio inservible…): la canción puede seguir con la voz del propio motor de música."""


class CuotaAgotada(VozNoDisponible):
    """La cuota gratuita DIARIA de Gemini está agotada en todos los modelos de voz y en todas las claves: esperar minutos no sirve, hasta el reinicio no hay nada que hacer."""


def _huella_clave(k=None):
    k = clave() if k is None else k
    return hashlib.sha1(k.encode("utf8")).hexdigest()[:10] if k else ""


def _ruta_estado(base, k=None):
    """Archivo de estado de una clave: la principal usa el de siempre (gemini-cuota.json, gemini-uso.json); cada clave de respaldo, el suyo, con su huella en el nombre."""
    if k is None or k == clave(): return base
    return base[:-len(".json")] + "-" + _huella_clave(k) + ".json"


def _cuota_leer(k=None):
    """{modelo: instante (epoch) hasta el que no hay cuota diaria} de UNA clave (la principal si no se dice). Vacío si no hay archivo, está roto o pertenece a OTRA clave (si cambias de clave o de plan, se vuelve a probar)."""
    try:
        with open(_ruta_estado(CUOTA_F, k), encoding="utf8") as f: d = json.load(f)
    except (OSError, ValueError): return {}
    if not isinstance(d, dict) or d.get("clave") != _huella_clave(k) or not isinstance(d.get("modelos"), dict): return {}
    ahora = time.time()
    return {m: float(v) for m, v in d["modelos"].items() if isinstance(m, str) and isinstance(v, (int, float)) and v > ahora}


def _cuota_marcar(modelo, hasta, k=None):
    d = _cuota_leer(k); d[modelo] = float(hasta); ruta = _ruta_estado(CUOTA_F, k)
    try:
        os.makedirs(os.path.dirname(ruta), exist_ok=True); tmp = ruta + ".tmp"
        with open(tmp, "w", encoding="utf8") as f: json.dump({"clave": _huella_clave(k), "modelos": d}, f)
        os.replace(tmp, ruta)
    except OSError: pass


def _pares_libres(ks=None):
    """[(clave, modelo)] que aún tienen cuota diaria. Primero el MEJOR modelo en cada clave (una clave tras otra) y, solo si ese modelo está agotado en todas, el siguiente:
    la voz sale con el mejor modelo posible y las claves se gastan a su turno."""
    ks = claves() if ks is None else ks; ag = {k: _cuota_leer(k) for k in ks}
    return [(k, m) for m in MODELOS_TTS for k in ks if m not in ag[k]]


_MALAS = {}     # huella de clave → instante hasta el que Google no la acepta (mal copiada, revocada…): no se insiste con ella un rato


def _clave_mala(k):
    return _MALAS.get(_huella_clave(k), 0) > time.time()


def _rechazo_de_clave(e):
    """True si el error HTTP dice que Google no acepta ESA CLAVE (mal copiada, caducada, revocada o filtrada); cualquier otro error no es culpa de la clave."""
    try: t = e.read().decode("utf8", "replace").lower()
    except Exception: t = ""
    return e.code == 401 or (e.code in (400, 403) and any(x in t for x in ("api key not valid", "api_key_invalid", "api key expired", "api key not found", "reported as leaked")))


def _claves_utiles(ks):
    """Las claves que Google acepta. Lanza el error que toque si ya no queda con qué grabar: ninguna clave vale, o la cuota diaria está agotada en todas (y en todos los modelos)."""
    buenas = [k for k in ks if not _clave_mala(k)]
    if not buenas: raise VozNoDisponible("Google no acepta " + ("la clave" if len(ks) == 1 else "ninguna de las claves") + " de Gemini (mal copiada o revocada): revisa GEMINI_API_KEY en el archivo .env.")
    if not _pares_libres(buenas): raise CuotaAgotada(mensaje_cuota())
    return buenas


def _seg_hasta_reinicio():
    """Segundos hasta la medianoche del Pacífico (cuando Google renueva la cuota diaria gratuita)."""
    try:
        from zoneinfo import ZoneInfo
        ahora = datetime.datetime.now(ZoneInfo("America/Los_Angeles"))
        return max(60.0, (datetime.datetime.combine(ahora.date() + datetime.timedelta(days=1), datetime.time(0, 5), tzinfo=ahora.tzinfo) - ahora).total_seconds())
    except Exception:
        ahora = datetime.datetime.utcnow(); return max(60.0, (datetime.datetime.combine(ahora.date() + datetime.timedelta(days=1), datetime.time(8, 5)) - ahora).total_seconds())


def _info_429(e):
    """(diaria, segundos, tope) de un HTTP 429 de Gemini. diaria=True si es el tope DIARIO gratuito (esperar minutos no sirve); segundos = lo que Google dice que hay que esperar (o None);
    tope = cuántas peticiones al día permite Google para ese modelo, si lo dice (o None)."""
    try: cuerpo = json.loads(e.read().decode("utf8", "replace")).get("error", {}) or {}
    except Exception: cuerpo = {}
    diaria = False; seg = None; tope = None
    for d in (cuerpo.get("details") or []) if isinstance(cuerpo, dict) else []:
        if not isinstance(d, dict): continue
        for v in d.get("violations") or []:
            if isinstance(v, dict) and "perday" in (str(v.get("quotaId", "")) + str(v.get("quotaMetric", ""))).lower():
                diaria = True
                if str(v.get("quotaValue", "")).strip().isdigit(): tope = int(str(v["quotaValue"]).strip())
        m = re.match(r"^\s*(\d+(?:\.\d+)?)s\s*$", str(d.get("retryDelay") or ""))
        if m: seg = float(m.group(1))
    if isinstance(cuerpo, dict) and "per day" in str(cuerpo.get("message", "")).lower(): diaria = True
    return diaria, seg, tope


def _hora_local(t):
    ahora = datetime.datetime.now(); d = datetime.datetime.fromtimestamp(t)
    dia = "hoy" if d.date() == ahora.date() else ("mañana" if d.date() == ahora.date() + datetime.timedelta(days=1) else d.strftime("%d/%m"))
    return f"{d.strftime('%H:%M')} de {dia}" if dia != "hoy" else f"{d.strftime('%H:%M')} de hoy"


def mensaje_cuota():
    ks = claves(); todos = [h for k in ks for h in _cuota_leer(k).values()]
    vuelve = min(todos) if todos else time.time() + _seg_hasta_reinicio(); n = resumen_uso()["total"]; de = f"en tus {len(ks)} claves; " if len(ks) > 1 else ""
    return (f"Se acabó la cuota gratuita DIARIA de la voz de Gemini ({de}peticiones contadas hoy: {n}). Se renueva hacia las {_hora_local(vuelve)} (hora de este Mac). "
            "Hasta entonces crea la canción sin «Voz de Gemini» o espera; las estrofas ya grabadas se guardan.")


# ── MEDIDOR de peticiones: cuenta cada petición REAL enviada a Gemini (no lo que «crees» que gasta una canción), por modelo y por día de Google ──
_LK = threading.Lock()


def _dia_de(t):
    """El día de la cuota gratuita de Gemini al que pertenece el instante t: acaba a medianoche del Pacífico (America/Los_Angeles)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(t, ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:
        return (datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=t - 8 * 3600)).strftime("%Y-%m-%d")


def _uso_total(d):
    return sum(int(v.get(k, 0) or 0) for v in (d.get("modelos") or {}).values() if isinstance(v, dict) for k in ("ok", "limite", "error"))


def _uso_leer(k=None):
    """El medidor de HOY (día de Google) de UNA clave (la principal si no se dice). Si cambió el día, lo de ayer pasa al historial; si cambia la clave, empieza de cero. Nunca falla: sin archivo o roto, arranca vacío."""
    ahora = time.time(); hoy = _dia_de(ahora); h = _huella_clave(k)
    try:
        with open(_ruta_estado(USO_F, k), encoding="utf8") as f: d = json.load(f)
    except (OSError, ValueError): d = None
    if not isinstance(d, dict) or d.get("clave") != h or not isinstance(d.get("modelos"), dict):
        return {"clave": h, "dia": hoy, "inicio": ahora, "modelos": {}, "limites": {}, "historial": {}}
    if not isinstance(d.get("inicio"), (int, float)): d["inicio"] = ahora
    if not isinstance(d.get("limites"), dict): d["limites"] = {}
    if not isinstance(d.get("historial"), dict): d["historial"] = {}
    if d.get("dia") != hoy:
        d["historial"][str(d.get("dia"))] = _uso_total(d)
        d["historial"] = dict(sorted(d["historial"].items())[-14:]); d["dia"] = hoy; d["modelos"] = {}
    return d


def _uso_guardar(d, k=None):
    """Escribe el medidor de la clave k (la principal si no se dice) de forma atómica. Solo guarda la huella de la clave, nunca la clave."""
    ruta = _ruta_estado(USO_F, k)
    os.makedirs(os.path.dirname(ruta), exist_ok=True); tmp = ruta + ".tmp"
    with open(tmp, "w", encoding="utf8") as f: json.dump(d, f)
    os.replace(tmp, ruta)


def _uso_sumar(modelo, resultado, tope=None, k=None):
    """Apunta UNA petición real enviada a Gemini (con la clave k; la principal si no se dice). resultado: 'ok' (devolvió audio), 'limite' (HTTP 429: rechazada por la cuota) o 'error' (cualquier otro fallo tras salir la petición). Nunca falla."""
    try:
        with _LK:
            d = _uso_leer(k); m = d["modelos"].get(modelo)
            if not isinstance(m, dict): m = d["modelos"][modelo] = {"ok": 0, "limite": 0, "error": 0}
            m[resultado] = int(m.get(resultado, 0) or 0) + 1
            if tope: d["limites"][modelo] = int(tope)
            _uso_guardar(d, k)
    except Exception: pass


def _contar(modelo, resultado, tope=None, cont=None, k=None):
    """Una petición salió hacia Gemini: se apunta en el medidor (de esa clave) y en el contador de la canción en curso (si lo hay)."""
    _uso_sumar(modelo, resultado, tope, k)
    if cont is not None: cont["n"] = cont.get("n", 0) + 1


def _lineas_clave(k, n):
    """El medidor de UNA clave: lo de hoy por modelo, qué modelos tiene con cuota y cuándo vuelve si ninguno."""
    with _LK:
        d = _uso_leer(k)
        try:
            if not os.path.exists(_ruta_estado(USO_F, k)): _uso_guardar(d, k)   # el medidor «empieza a contar» la primera vez que se mira: esa hora se queda fija en vez de cambiar en cada lectura o reinicio
        except Exception: pass
    ag = _cuota_leer(k); ms = []
    for m in MODELOS_TTS:
        v = d["modelos"].get(m) if isinstance(d["modelos"].get(m), dict) else {}
        ms.append({"modelo": m, "ok": int(v.get("ok", 0) or 0), "limite": int(v.get("limite", 0) or 0), "error": int(v.get("error", 0) or 0), "tope": d["limites"].get(m), "agotado_hasta": ag.get(m)})
    libres = len([m for m in MODELOS_TTS if m not in ag])
    return {"n": n, "dia": d["dia"], "inicio": d["inicio"], "historial": d.get("historial") or {}, "modelos": ms, "libres": libres, "vuelve": (min(ag.values()) if ag and not libres else None),
            "total": sum(x["ok"] + x["limite"] + x["error"] for x in ms), "mala": bool(k) and _clave_mala(k)}


def resumen_uso():
    """Lo que enseña el medidor: peticiones de HOY (en total y por modelo, sumando todas las claves), el tope diario que dijo Google, qué modelos siguen con cuota en alguna clave y cuándo se renueva.
    «por_clave» trae lo mismo clave a clave."""
    ks = claves(); cs = [_lineas_clave(k, i + 1) for i, k in enumerate(ks)] or [_lineas_clave(None, 1)]
    ms = []
    for i, m in enumerate(MODELOS_TTS):
        por = [c["modelos"][i] for c in cs]; topes = [x["tope"] for x in por if x["tope"]]; hastas = [x["agotado_hasta"] for x in por]
        ms.append({"modelo": m, "ok": sum(x["ok"] for x in por), "limite": sum(x["limite"] for x in por), "error": sum(x["error"] for x in por), "tope": (max(topes) if topes else None),
                   "agotado_hasta": (min(hastas) if all(h is not None for h in hastas) else None)})
    s = lambda k: sum(x[k] for x in ms); libres = len([x for x in ms if x["agotado_hasta"] is None]); vs = [x["agotado_hasta"] for x in ms if x["agotado_hasta"] is not None]
    ayeres = [c["historial"].get(_dia_de(time.time() - 86400)) for c in cs]; ayeres = [a for a in ayeres if isinstance(a, int)]
    desdes = [c["inicio"] for c in cs if _dia_de(c["inicio"]) == c["dia"]]
    return {"dia": cs[0]["dia"], "total": s("ok") + s("limite") + s("error"), "ok": s("ok"), "limite": s("limite"), "error": s("error"), "modelos": ms, "libres": libres, "total_modelos": len(MODELOS_TTS),
            "vuelve": (min(vs) if vs and not libres else None), "renueva": time.time() + _seg_hasta_reinicio(), "ayer": (sum(ayeres) if ayeres else None),
            "desde": (min(desdes) if desdes else None), "clave": bool(ks), "claves": len(ks),
            "por_clave": [{k: c[k] for k in ("n", "total", "libres", "vuelve", "mala")} for c in cs] if ks else []}


def texto_uso(r=None, sep="\n"):
    """El medidor en frases (panel Sistema y selector de voz). La primera línea es el resumen; luego una por modelo con actividad."""
    r = r or resumen_uso()
    if not r["clave"]: return "Sin clave de Gemini: la voz de Gemini no está disponible."
    if r["total"] == 0: l1 = "Hoy no se ha hecho ninguna petición a Gemini."
    else: l1 = f"Hoy {r['total']} {'petición' if r['total'] == 1 else 'peticiones'} a Gemini (grabaron voz: {r['ok']} · rechazadas por el límite: {r['limite']} · con error: {r['error']})."
    l1 += (f" Cuota diaria AGOTADA: vuelve hacia las {_hora_local(r['vuelve'])}." if r["libres"] == 0 else f" Modelos con cuota: {r['libres']} de {r['total_modelos']}.")
    ls = [l1]
    if r.get("claves", 1) > 1:   # varias claves: cuántas tienen cuota ahora y cómo va cada una (cuando una se agota, se pasa sola a la siguiente)
        con = len([x for x in r["por_clave"] if x["libres"] > 0 and not x["mala"]])
        ls.append(f"Tienes {r['claves']} claves de Gemini ({con} con cuota ahora): cuando una se agota, pasa sola a la siguiente.")
        for x in r["por_clave"]:
            est = " · Google no la acepta (revísala)" if x["mala"] else (f" · agotada hasta las {_hora_local(x['vuelve'])}" if x["libres"] == 0 and x["vuelve"] else f" · con cuota ({x['libres']} de {r['total_modelos']} modelos)")
            ls.append(f"· clave {x['n']}: {x['total']} {'petición' if x['total'] == 1 else 'peticiones'}{est}")
    for m in r["modelos"]:
        if m["ok"] or m["limite"] or m["error"] or m["agotado_hasta"]:
            ls.append(f"· {m['modelo']}: grabadas {m['ok']} · rechazadas {m['limite']} · con error {m['error']}"
                      + (f" · tope diario de Google: {m['tope']}" if m["tope"] else "") + (" · agotado hasta el reinicio" if m["agotado_hasta"] else ""))
    if r.get("desde"): ls.append(f"(El medidor empezó a contar hoy a las {datetime.datetime.fromtimestamp(r['desde']).strftime('%H:%M')}: lo anterior de hoy no está contado.)")
    if r.get("ayer") is not None: ls.append(f"Ayer: {r['ayer']} {'petición' if r['ayer'] == 1 else 'peticiones'}.")
    return sep.join(ls)


def tts(texto, voz="Puck", dir_="", log=None, cont=None):
    """Una estrofa a audio. Cada petición que SALE hacia Gemini se apunta en el medidor. `cont` = {"n": enviadas, "max": tope, "esp": esperadas} de la canción en curso:
    si se llega al tope se para en seco (un fallo repetido no puede gastarse la cuota del día)."""
    ks = claves()
    if not ks: raise RuntimeError("Falta la clave gratuita de Gemini (GEMINI_API_KEY) para la voz.")
    cuerpo = {"contents": [{"parts": [{"text": (f"[{dir_}] " if dir_ else "") + texto}]}],
              "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voz}}}}}
    err = None; frio = cont.setdefault("frio", {}) if cont is not None else {}   # (clave, modelo) frenados por el límite POR MINUTO: esta canción los prueba los últimos en vez de insistir
    for ronda in range(4):
        pares = _pares_libres(_claves_utiles(ks))      # sin llamar a Gemini: si ya se sabe que no hay cuota (o que Google no acepta las claves) se para aquí
        espera = 12 + 12 * ronda; ahora = time.time(); frenado = lambda p: frio.get((_huella_clave(p[0]), p[1]), 0) > ahora
        for k, mod in [p for p in pares if not frenado(p)] + [p for p in pares if frenado(p)]:
            if _clave_mala(k): continue                 # Google la rechazó hace un momento, en esta misma vuelta
            if cont is not None and cont.get("max") and cont.get("n", 0) >= cont["max"]:
                raise VozNoDisponible(f"Paro aquí para no gastar tu cuota: ya van {cont['n']} peticiones a Gemini en esta canción (lo normal son {cont.get('esp', '?')}). Lo ya grabado se guarda; vuelve a pulsar Crear en unos minutos.")
            n_k = ks.index(k) + 1
            try:
                r = json.load(u.urlopen(u.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{mod}:generateContent", json.dumps(cuerpo).encode(), {"Content-Type": "application/json", "x-goog-api-key": k}), timeout=120))
            except urllib.error.HTTPError as e:
                err = f"{mod}: HTTP {e.code}"
                if e.code == 429:
                    diaria, seg, tope = _info_429(e); _contar(mod, "limite", tope if diaria else None, cont, k)
                    if diaria: _cuota_marcar(mod, time.time() + (seg if seg and seg > 60 else _seg_hasta_reinicio()), k)   # tope DIARIO: este modelo, con esta clave, no vuelve hasta el reinicio
                    else:                                                                                                    # tope por minuto: Google dice cuánto esperar
                        frio[(_huella_clave(k), mod)] = time.time() + (seg + 1 if seg else 60)
                        if seg: espera = max(espera, min(75.0, seg + 1))
                else:
                    if _rechazo_de_clave(e): _MALAS[_huella_clave(k)] = time.time() + 1800; err = f"Google no acepta la clave {n_k} de Gemini"   # mal copiada o revocada: no se insiste con ella
                    _contar(mod, "error", None, cont, k)
                continue
            except urllib.error.URLError as e:                      # sin conexión: la petición ni llegó a salir, no se cuenta
                err = f"{mod}: sin conexión ({str(getattr(e, 'reason', e))[:60]})"; continue
            except Exception as e:                                  # tiempo agotado a medias, respuesta cortada…: la petición sí salió
                err = f"{mod}: {str(e)[:80]}"; _contar(mod, "error", None, cont, k); continue
            try:
                p = r["candidates"][0]["content"]["parts"][0]["inlineData"]; datos = base64.b64decode(p["data"])
            except Exception:
                err = f"{mod}: respuesta sin audio"; _contar(mod, "error", None, cont, k); continue
            if len(datos) > 4000:
                _contar(mod, "ok", None, cont, k)
                if cont is not None:
                    if log and cont.get("k") not in (None, n_k): log(f"La clave {cont['k']} de Gemini no tiene cuota ahora; sigo con la clave {n_k}…")
                    cont["k"] = n_k
                return datos, p.get("mimeType", "")
            err = f"{mod}: audio demasiado corto"; _contar(mod, "error", None, cont, k)
        _claves_utiles(ks)      # si en esta vuelta se agotó la cuota diaria (o Google rechazó las claves), se para ya en vez de esperar en vano
        if ronda < 3:
            if log: log(f"Gemini va justo de cuota; espero un momento y sigo… ({err})")
            time.sleep(espera)
    raise VozNoDisponible("Gemini no pudo grabar la voz ahora mismo: " + str(err))


# ── Estrofas ya grabadas (para reintentar sin gastar cuota) ──
def _clave_toma(texto, voz, dir_):
    return hashlib.sha1(re.sub(r"\s+", " ", f"{voz}|{dir_}|{texto}".lower()).strip().encode("utf8")).hexdigest()[:24]


def _cache_ruta(texto, voz, dir_): return os.path.join(CACHE_D, _clave_toma(texto, voz, dir_) + ".wav")


def _cache_buscar(texto, voz, dir_):
    """El clip guardado de esta estrofa con esta voz y dirección (si existe, es reciente y se oye), o None."""
    p = _cache_ruta(texto, voz, dir_)
    try:
        if os.path.isfile(p) and time.time() - os.path.getmtime(p) < CACHE_HORAS * 3600 and _clip_valido(p): return p
    except OSError: pass
    return None


def _cache_guardar(fin, texto, voz, dir_):
    try:
        os.makedirs(CACHE_D, exist_ok=True); p = _cache_ruta(texto, voz, dir_); shutil.copyfile(fin, p + ".tmp"); os.replace(p + ".tmp", p)
        fs = sorted((os.path.join(CACHE_D, f) for f in os.listdir(CACHE_D) if f.endswith(".wav")), key=os.path.getmtime)
        for f in fs[:max(0, len(fs) - 300)] + [f for f in fs if time.time() - os.path.getmtime(f) > CACHE_HORAS * 3600]:   # tope de 300 clips y 36 h de vida
            try: os.remove(f)
            except OSError: pass
        return p
    except OSError: return None


def consumir(plan):
    """La canción ya está hecha: sus estrofas guardadas se borran (una canción nueva con la misma letra grabará voz nueva)."""
    for p in (plan or {}).get("tomas_cache") or []:
        try: os.remove(p)
        except OSError: pass


def sin_cuota(letra=None, voz="Puck", acento=None, idioma=None, rap=True, usar_cache=True):
    """None si se puede grabar la voz (alguna clave tiene cuota en algún modelo); si no, el mensaje que lo explica. Con letra conocida, si TODAS sus estrofas están ya guardadas de un intento anterior no hace falta cuota."""
    if _pares_libres(claves()): return None
    if letra and usar_cache:
        dir_ = direccion(acento, rap, idioma); tz = trozos(letra)
        if tz and all(_cache_buscar(tx, voz, dir_) for _, tx in tz): return None
    return mensaje_cuota()


def aviso_respaldo(e=None):
    """Frase corta (para el mensaje de la canción) que explica por qué Gemini no pudo grabar la voz y la canción sigue con la voz del propio motor de música.
    `e` = la excepción (VozNoDisponible o CuotaAgotada) o el texto de sin_cuota(); sin nada se da por falta de cuota."""
    if e is None or isinstance(e, (str, CuotaAgotada)):
        try: v = resumen_uso().get("vuelve")
        except Exception: v = None
        return "Gemini se quedó sin cuota gratis" + (f" (vuelve hacia las {_hora_local(v)})" if v else "")
    t = str(e).strip()
    if t.startswith("Paro aquí"): return "Gemini no respondió bien y paré para no gastar tu cuota"
    if t.startswith("Google no acepta"): return t.split(" (")[0]
    if t.startswith("Gemini no me dio un audio válido"): return "Gemini devolvió audios que no se oían"
    return "Gemini no pudo grabar la voz" + (" (" + re.sub(r"^Gemini no pudo grabar la voz ahora mismo:\s*", "", t)[:90].rstrip(" .") + ")" if t else "")


def duracion(f):
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", f], capture_output=True, text=True).stdout.strip()
        return float(r or 0)
    except (ValueError, OSError): return 0.0


def _ffmpeg(args):
    """Ejecuta ffmpeg; si falla, el error dice el MOTIVO real (la última línea de lo que cuenta ffmpeg), no el comando entero con rutas."""
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error"] + list(args), capture_output=True, text=True)
    if r.returncode != 0:
        det = [x.strip() for x in (r.stderr or "").splitlines() if x.strip()]
        raise RuntimeError("ffmpeg no pudo procesar el audio" + (": " + det[-1][:160] if det else f" (código {r.returncode})"))


def _volumen_max(f):
    """Volumen máximo del audio en dB (None si no se puede leer). Un clip de voz por debajo de −45 dB es silencio."""
    try: r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", f, "-af", "volumedetect", "-f", "null", "-"], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired): return None
    m = re.search(r"max_volume:\s*(-?[\d.]+|-inf)\s*dB", r.stderr or "")
    if not m: return None
    try: return float(m.group(1))
    except ValueError: return None


def _clip_valido(f):
    """Un clip de voz sirve si dura algo y se oye de verdad (ni vacío ni mudo)."""
    return duracion(f) >= 0.5 and (_volumen_max(f) or -99.0) > -45.0


def _pcm_a_wav(datos, mime, ruta):
    """PCM crudo de 16 bits, mono, a la frecuencia que diga el tipo (24 kHz si no dice nada): le pone cabecera WAV."""
    import wave
    m = re.search(r"rate=(\d+)", (mime or "").lower()); rate = int(m.group(1)) if m else 24000
    if not 8000 <= rate <= 96000: rate = 24000
    with wave.open(ruta, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(datos[: len(datos) // 2 * 2])   # un byte suelto al final sobra


def _guardar_wav(datos, mime, ruta):
    """Deja el audio de Gemini como un archivo que ffmpeg pueda abrir. Se mira el CONTENIDO y no solo el «tipo» que declara: según el modelo, Gemini manda PCM crudo SIN cabecera
    con tipos distintos (audio/L16;codec=pcm;rate=24000, audio/l16, audio/pcm, vacío…) o ya un archivo con cabecera (WAV, MP3, Ogg, FLAC…)."""
    if not datos: raise RuntimeError("Gemini devolvió un audio vacío.")
    if datos[:4] in (b"RIFF", b"OggS", b"fLaC", b"\x1aE\xdf\xa3") or datos[:3] == b"ID3" or datos[4:8] == b"ftyp":
        with open(ruta, "wb") as f: f.write(datos)
        if duracion(ruta) > 0.2: return      # ya era un archivo de audio de verdad
    _pcm_a_wav(datos, mime, ruta)


def _recortar(src, dst):
    """Quita el silencio del principio y del final de la estrofa. Si el recorte falla o se lo come todo, se queda con el clip entero: mejor una pausa de más que perder la canción."""
    af = "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.05,areverse,silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.05,areverse"
    try:
        _ffmpeg(["-i", src, "-af", af, "-ar", "24000", "-ac", "1", dst])
        if os.path.isfile(dst) and duracion(dst) >= 0.5: return
    except RuntimeError: pass
    _ffmpeg(["-i", src, "-ar", "24000", "-ac", "1", dst])


def trozos(letra):
    """[(etiqueta, texto)] — cada sección en grupos de hasta 4 versos."""
    out = []; et = ""; ls = []
    def cierra():
        for i in range(0, len(ls), 4):
            if ls[i:i + 4]: out.append((et, "\n".join(ls[i:i + 4])))
    for ln in str(letra or "").splitlines():
        s = re.sub(r"\*\*|__", "", ln.strip())
        if not s or s.startswith(("#", "---")): continue
        if s.startswith("["): cierra(); et = s.strip("[] ").lower(); ls = []; continue
        if re.match(r"^[\(\*_].*[\)\*_]$", s): continue
        ls.append(s)
    cierra()
    return out


def preparar(letra, voz, acento, bpm, carpeta, log=None, rap=True, tope=270, intro_bars=2, outro_bars=2, idioma=None, usar_cache=True, contador=None):
    """Graba la voz con Gemini por estrofas y calcula duración y BPM de la base. Devuelve el plan.
    Cada estrofa grabada se guarda al momento: si la canción falla más tarde (motor, disco…), el siguiente intento la reutiliza y NO gasta cuota (usar_cache=False graba todo de nuevo).
    Tope de seguridad: como mucho 2 peticiones por estrofa distinta + 4; si se supera, para con un aviso en vez de seguir gastando la cuota del día.
    `contador` (opcional): un dict que se rellena con las peticiones enviadas ({"n": …}); así quien llama sabe cuántas gastó aunque la grabación falle a medias."""
    os.makedirs(carpeta, exist_ok=True); tz = trozos(letra)
    if not tz: raise RuntimeError("No hay letra que grabar.")
    dir_ = direccion(acento, rap, idioma); cache = {}; piezas = []; tomas = []; unicas = {}; previas = {}
    for _, tx in tz: unicas.setdefault(re.sub(r"\W+", " ", tx.lower()).strip(), tx)      # las estrofas repetidas (el estribillo) se graban una sola vez
    if usar_cache:
        for k_t, tx in unicas.items():
            pc = _cache_buscar(tx, voz, dir_)
            if pc: previas[k_t] = pc
    faltan = len(unicas) - len(previas); cont = contador if isinstance(contador, dict) else {}; cont.update({"n": 0, "max": 2 * faltan + 4, "esp": faltan})
    for n, (et, tx) in enumerate(tz):
        clave_t = re.sub(r"\W+", " ", tx.lower()).strip()
        if clave_t not in cache:
            fin = os.path.join(carpeta, f"c{n}.wav")
            if clave_t in previas:
                shutil.copyfile(previas[clave_t], fin); tomas.append(previas[clave_t])
                if log: log(f"Reutilizo la voz ya grabada de la estrofa {n + 1}/{len(tz)} (no gasta cuota)…")
            else:
                crudo = os.path.join(carpeta, f"c{n}_raw.wav"); fallo = None
                for intento in range(3):   # si el audio llega ilegible o mudo se pide otra toma de ESA estrofa (no se pierde la canción por una respuesta mala)
                    if log: log(f"Gemini graba la voz ({n + 1}/{len(tz)}) · peticiones de esta canción: {cont['n']} · hoy en total: {resumen_uso()['total']}…" + (f" (el audio llegó mal; otra toma, intento {intento + 1}/3)" if intento else ""))
                    datos, mime = tts(tx, voz, dir_, log, cont)
                    try:
                        _guardar_wav(datos, mime, crudo); _recortar(crudo, fin)
                        if _clip_valido(fin): fallo = None; break
                        fallo = "el audio salió mudo o vacío"
                    except (RuntimeError, OSError, ValueError) as e: fallo = str(e) or e.__class__.__name__
                if fallo: raise VozNoDisponible(f"Gemini no me dio un audio válido para la estrofa {n + 1} de {len(tz)} tras 3 intentos ({fallo[:140]}). Vuelve a pulsar Crear en un momento.")
                if usar_cache:
                    pc = _cache_guardar(fin, tx, voz, dir_)
                    if pc: tomas.append(pc)
            cache[clave_t] = (fin, duracion(fin))
        piezas.append({"etq": et, "texto": tx, "wav": cache[clave_t][0], "dur": cache[clave_t][1]})
    bpm = max(70, min(150, int(bpm or 92)))
    for _ in range(3):   # si no cabe en la duración máxima, sube el tempo
        bar = 240.0 / bpm; barras = sum(max(1, round(p["dur"] / bar)) for p in piezas)
        total = (intro_bars + barras + outro_bars) * bar + 3
        if total <= tope: break
        bpm = min(150, int(bpm * total / tope) + 1)
    return {"piezas": piezas, "bpm": bpm, "duracion": int(min(tope, max(20, math.ceil(total)))), "intro": intro_bars, "carpeta": carpeta, "tomas_cache": tomas, "peticiones": cont["n"], "reutilizadas": len(previas)}


_PULSO = r'''
import sys, json, numpy as np, librosa
y, sr = librosa.load(sys.argv[1], sr=22050, mono=True); pedido = float(sys.argv[2])
env = librosa.onset.onset_strength(y=y, sr=sr)
t, b = librosa.beat.beat_track(onset_envelope=env, sr=sr, start_bpm=pedido, tightness=120)
t = float(np.atleast_1d(t)[0])
while t < pedido * 0.75: t *= 2
while t > pedido * 1.5: t /= 2
tb = librosa.frames_to_time(b, sr=sr); fr = np.array(b)
mejor = 0; val = -1
for k in range(4):
    sel = fr[k::4][:24]
    v = float(env[sel].mean()) if len(sel) else 0
    if v > val: val = v; mejor = k
print(json.dumps({"bpm": round(t, 2), "primer": float(tb[mejor]) if len(tb) > mejor else 0.0}))
'''


def pulso(base_wav, bpm_pedido, py):
    try:
        r = subprocess.run([py, "-c", _PULSO, base_wav, str(bpm_pedido)], capture_output=True, text=True, timeout=240, env={**os.environ, "OMP_NUM_THREADS": "4", "KMP_DUPLICATE_LIB_OK": "TRUE"})
        d = json.loads(r.stdout.strip().splitlines()[-1]); bpm = float(d["bpm"])
        if abs(bpm - bpm_pedido) / bpm_pedido > 0.12: bpm = float(bpm_pedido)   # detección dudosa: confío en el tempo pedido
        return bpm, max(0.0, float(d["primer"]))
    except Exception:
        return float(bpm_pedido), 0.0


def base_sin_voces(base_wav, carpeta, py, log=None):
    """El motor de música a veces cuela voces (en inglés o español) aunque se le pida instrumental: Demucs las quita y deja SOLO la música."""
    tmp = os.path.join(carpeta, "demucs-base"); shutil.rmtree(tmp, ignore_errors=True)
    try:
        if log: log("Limpiando la base: quito cualquier voz que el motor haya colado (1-2 minutos)…")
        subprocess.run([py, "-m", "demucs", "--two-stems=vocals", "-o", tmp, "-n", "htdemucs", base_wav], capture_output=True, text=True, timeout=1500,
                       env={**os.environ, "OMP_NUM_THREADS": "4", "KMP_DUPLICATE_LIB_OK": "TRUE", "PYTORCH_ENABLE_MPS_FALLBACK": "1"})
        for raiz, _, fs in os.walk(tmp):
            if "no_vocals.wav" in fs:
                limpio = os.path.join(carpeta, "base-limpia.wav"); shutil.copy(os.path.join(raiz, "no_vocals.wav"), limpio); shutil.rmtree(tmp, ignore_errors=True); return limpio
    except Exception: pass
    shutil.rmtree(tmp, ignore_errors=True); return base_wav


def mezclar(plan, base_wav, salida_wav, py, log=None):
    """Coloca TODAS las estrofas en compases enteros sobre la base (sin voces coladas) y mezcla con compresión lateral."""
    base_wav = base_sin_voces(base_wav, plan["carpeta"], py, log)
    dur_base = duracion(base_wav)
    bpm, primer = pulso(base_wav, plan["bpm"], py); bar = 240.0 / bpm
    t = primer + plan["intro"] * bar; carpeta = plan["carpeta"]; entradas = []; colocadas = 0
    barras_l = [max(1, round(p["dur"] / bar)) for p in plan["piezas"]]
    hueco = max(1.0, dur_base - 1.0 - t); total = sum(barras_l) * bar
    esc = min(1.0, hueco / total) if total else 1.0     # si no cabe, se aprietan todas un poco en vez de cortar la canción
    for i, p in enumerate(plan["piezas"]):
        slot = barras_l[i] * bar * esc; L = slot * 0.96
        if t + 0.5 > dur_base: break
        f = min(1.45, max(0.7, p["dur"] / L)); out = os.path.join(carpeta, f"s{i}.wav")
        _ffmpeg(["-i", p["wav"], "-filter:a", f"atempo={f:.4f}", out])
        entradas.append((out, t)); t += slot; colocadas += 1
    if not entradas: raise RuntimeError("No pude colocar la voz sobre la base.")
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", base_wav]; fc = []
    for i, (f, ts) in enumerate(entradas):
        cmd += ["-i", f]; ms = int(ts * 1000); fc.append(f"[{i + 1}:a]aresample=44100,adelay={ms}|{ms}[v{i}]")
    n = len(entradas); mezcla_v = "".join(f"[v{i}]" for i in range(n)) + f"amix=inputs={n}:normalize=0:dropout_transition=0[vb]" if n > 1 else "[v0]anull[vb]"
    fc.append(mezcla_v)
    # la voz se rellena con silencio hasta la duración de la base: sin esto el compresor lateral terminaba con la última estrofa y se perdía el final instrumental (la canción acababa en seco)
    relleno = f",apad=whole_dur={dur_base:.3f}" if dur_base > 0.5 else ""
    fc.append("[vb]highpass=f=85,acompressor=threshold=0.12:ratio=3:attack=5:release=90:makeup=2.5,aecho=0.8:0.55:70:0.16,volume=1.5" + relleno + "[vp]")
    fc.append("[vp]asplit=2[vs][vm]")
    fc.append("[0:a]aresample=44100,volume=0.8[ib]")
    fc.append("[ib][vs]sidechaincompress=threshold=0.035:ratio=6:attack=15:release=260[bg]")
    fc.append("[bg][vm]amix=inputs=2:duration=first:normalize=0[mix]")
    fc.append("[mix]alimiter=limit=0.95[out]")
    cmd += ["-filter_complex", ";".join(fc), "-map", "[out]", "-ar", "44100", "-ac", "2", salida_wav]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not os.path.isfile(salida_wav): raise RuntimeError("Falló la mezcla de la voz: " + (r.stderr or "")[-200:])
    return {"bpm": round(bpm, 1), "estrofas": colocadas, "de": len(plan["piezas"])}

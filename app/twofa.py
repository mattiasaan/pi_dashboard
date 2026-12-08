"""Verifica in due passaggi con Telegram, solo per i dispositivi nuovi.

Dopo la password giusta, un dispositivo mai visto riceve un codice di 6 cifre sul Telegram della dashboard. Inserito il
codice, il dispositivo viene ricordato (cookie firmato) per TWOFA_REMEMBER_DAYS giorni: le volte dopo basta la password.
La sessione è legata al dispositivo, quindi revocarlo da Sistema lo fa uscire subito.
Attiva solo se il bot Telegram è configurato, TWOFA non è false e l'interruttore in Sistema è acceso.
"""
import hashlib
import hmac
import re
import secrets
import threading
import time

from . import alerts, config, db

DEVICE_COOKIE = "pidash_device"
CODE_TTL = 300              # secondi di validità di un codice
MAX_TRIES = 5               # tentativi per codice
MAX_RESENDS = 3
MAX_PENDING = 20
_pending: dict[str, dict] = {}
_lock = threading.Lock()
_secret = b""
_touched: dict[str, float] = {}


def init(secret: str) -> None:
    global _secret
    _secret = hashlib.sha256(b"device:" + secret.encode()).digest()


def available() -> bool:
    """Si può usare: bot configurato e non spenta da .env."""
    return config.TWOFA and alerts.telegram_enabled()


def active() -> bool:
    return available() and bool(alerts.load_settings().get("twofa", True))


def remember_days() -> int:
    return config.TWOFA_REMEMBER_DAYS


# ------------------------------------------------------------------ dispositivi
def device_name(ua: str) -> str:
    """«Chrome su Android», «Safari su iPhone»...: solo per riconoscerlo nell'elenco."""
    ua = ua or ""
    os_ = next((n for k, n in (("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"),
                                ("Mac OS X", "Mac"), ("CrOS", "ChromeOS"), ("Linux", "Linux")) if k in ua), "dispositivo")
    br = next((n for k, n in (("Edg/", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS", "Firefox"),
                               ("CriOS", "Chrome"), ("Chrome/", "Chrome"), ("Safari/", "Safari")) if k in ua), "Browser")
    return f"{br} su {os_}"


def _sig(dev_id: str) -> str:
    return hmac.new(_secret, dev_id.encode(), hashlib.sha256).hexdigest()


def device_cookie(dev_id: str) -> str:
    return f"{dev_id}.{_sig(dev_id)}"


def device_from_cookie(value: str | None, now: float | None = None) -> dict | None:
    if not value or "." not in value:
        return None
    dev_id, sig = value.rsplit(".", 1)
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", dev_id) or not hmac.compare_digest(sig, _sig(dev_id)):
        return None
    d = db.device_get(dev_id)
    return d if d and d["expires"] > (now or time.time()) else None


def device_valid(dev_id: str, ip: str | None = None) -> bool:
    """La sessione appartiene a un dispositivo ancora ricordato? Aggiorna «ultimo accesso» ogni 10 minuti."""
    d = db.device_get(dev_id)
    now = time.time()
    if not d or d["expires"] <= now:
        return False
    if now - _touched.get(dev_id, 0) > 600:
        _touched[dev_id] = now
        db.device_touch(dev_id, int(now), ip)
    return True


def remember(name: str, ip: str, now: float | None = None) -> str:
    now = int(now or time.time())
    dev_id = secrets.token_urlsafe(24)
    db.device_add(dev_id, name, ip, now, now + remember_days() * 86400)
    return dev_id


# ------------------------------------------------------------------ codici
def _hash(code: str) -> str:
    return hmac.new(_secret, code.encode(), hashlib.sha256).hexdigest()


def _send(p: dict) -> None:
    alerts.send_telegram_sync(
        f"🔐 Codice di accesso alla dashboard del Raspberry: {p['code']}\n"
        f"Richiesto da {p['name']} (IP {p['ip']}). Scade tra {CODE_TTL // 60} minuti.\n"
        "Se non sei tu, non inserirlo e cambia la password della dashboard.")


def start(ip: str, ua: str, now: float | None = None) -> str:
    """Crea una richiesta e invia il codice. RuntimeError se Telegram non risponde."""
    now = now or time.time()
    with _lock:
        for k in [k for k, p in _pending.items() if p["exp"] < now]:
            _pending.pop(k)
        if len(_pending) >= MAX_PENDING:
            raise RuntimeError("Troppe richieste di codice in sospeso: riprova tra qualche minuto")
        ch = secrets.token_urlsafe(18)
        code = f"{secrets.randbelow(10 ** 6):06d}"
        p = {"code": code, "hash": _hash(code), "exp": now + CODE_TTL, "tries": 0, "resends": 0, "ip": ip,
             "name": device_name(ua)}
        _pending[ch] = p
    try:
        _send(p)
    except RuntimeError:
        with _lock:
            _pending.pop(ch, None)
        raise
    p["code"] = ""                       # in memoria resta solo l'impronta
    return ch


def resend(ch: str, now: float | None = None) -> None:
    now = now or time.time()
    with _lock:
        p = _pending.get(ch)
        if not p or p["exp"] < now:
            raise LookupError("Richiesta scaduta: rimetti la password")
        if p["resends"] >= MAX_RESENDS:
            raise PermissionError("Hai già chiesto troppi codici: rimetti la password")
        code = f"{secrets.randbelow(10 ** 6):06d}"
        p.update(code=code, hash=_hash(code), exp=now + CODE_TTL, tries=0, resends=p["resends"] + 1)
    _send(p)
    p["code"] = ""


def verify(ch: str, code: str, now: float | None = None) -> dict:
    """Controlla il codice. Ritorna i dati della richiesta; LookupError se scaduta, ValueError se sbagliato."""
    now = now or time.time()
    code = re.sub(r"\D", "", code or "")
    with _lock:
        p = _pending.get(ch)
        if not p or p["exp"] < now:
            _pending.pop(ch, None)
            raise LookupError("Codice scaduto: chiedine un altro o rimetti la password")
        p["tries"] += 1
        if not hmac.compare_digest(_hash(code), p["hash"]):
            if p["tries"] >= MAX_TRIES:
                _pending.pop(ch, None)
                raise LookupError("Troppi codici sbagliati: rimetti la password")
            raise ValueError(f"Codice sbagliato (tentativi rimasti: {MAX_TRIES - p['tries']})")
        return _pending.pop(ch)

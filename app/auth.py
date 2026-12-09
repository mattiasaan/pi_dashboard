"""Login con password singola, cookie di sessione firmato (HMAC) e limite ai tentativi.

La chiave che firma le sessioni dipende da un «giro» salvato nel database (non dalla password): cambiare
DASH_PASSWORD o usare «Esci dagli altri dispositivi» apre un giro nuovo e rende subito non valide tutte le sessioni.
"""
import hashlib
import hmac
import ipaddress
import secrets
import time

from fastapi import HTTPException, Request

from . import config, twofa

COOKIE = "pidash_session"
EPOCH_KEY = "session_epoch"
PW_KEY = "session_password"         # impronta della password con cui sono state firmate le sessioni
_secret = b""
_key: bytes | None = None
_fails: dict[str, list[float]] = {}
MAX_FAILS, WINDOW = 5, 300
# Le richieste che passano da un proxy sul Pi (tailscale serve) arrivano con l'indirizzo scritto in X-Forwarded-For.
# Un programma sul Pi potrebbe scriverne uno diverso a ogni tentativo: per loro c'è anche un contatore comune.
PROXY_KEY, PROXY_MAX = "via-proxy", 20


def init(secret: str) -> None:
    global _secret, _key
    _secret = secret.encode()
    _key = None


def _password_changed() -> bool:
    """La password è diversa da quella dell'ultima volta? Si confronta un'impronta lenta (PBKDF2, con il segreto del Pi
    come sale) salvata nel database: la password non entra mai nella chiave né nei cookie."""
    from . import db
    fp = hashlib.pbkdf2_hmac("sha256", config.PASSWORD.encode(), b"pidash-password|" + _secret, 50_000).hex()
    old = db.get_setting(PW_KEY, None)
    if old == fp:
        return False
    db.set_setting(PW_KEY, fp)
    return old is not None                      # la prima volta si salva e basta


def _signing_key() -> bytes:
    """Chiave delle sessioni: segreto del Pi + giro corrente. Il giro cambia con «Esci dagli altri dispositivi»
    e quando cambia la password, quindi entrambi chiudono subito tutte le sessioni aperte."""
    global _key
    if _key is None:
        from . import db
        if _password_changed():
            db.set_setting(EPOCH_KEY, secrets.token_hex(8))
        epoch = str(db.get_setting(EPOCH_KEY, "0"))
        _key = hmac.new(_secret, f"session|{epoch}".encode(), hashlib.sha256).digest()
    return _key


def revoke_all() -> None:
    """Nuovo giro: tutte le sessioni firmate finora non valgono più."""
    global _key
    from . import db
    db.set_setting(EPOCH_KEY, secrets.token_hex(8))
    _key = None


def make_token(device: str = "-", now: float | None = None) -> str:
    """Sessione firmata: scadenza e dispositivo. device: «-» (entrato senza verifica in due passaggi),
    l'id di un dispositivo ricordato, o «s~...» (verificato con il codice ma non ricordato)."""
    exp = int((now or time.time()) + config.SESSION_HOURS * 3600)
    payload = f"{exp}.{device}"
    sig = hmac.new(_signing_key(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def token_device(token: str | None, now: float | None = None) -> str | None:
    """Il dispositivo della sessione se la firma è buona e non è scaduta, altrimenti None."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    exp, dev, sig = parts
    if not exp.isdigit() or int(exp) < (now or time.time()) or not dev:
        return None
    good = hmac.new(_signing_key(), f"{exp}.{dev}".encode(), hashlib.sha256).hexdigest()
    return dev if hmac.compare_digest(sig, good) else None


def valid_token(token: str | None, now: float | None = None, ip: str | None = None) -> bool:
    dev = token_device(token, now)
    if dev is None:
        return False
    if dev == "-":                      # entrato senza codice: vale solo finché la verifica non è attiva
        return not twofa.active()
    if dev.startswith("s~"):            # codice inserito, dispositivo non ricordato: vale fino a fine sessione
        return True
    return twofa.device_valid(dev, ip)  # dispositivo ricordato: revocato o scaduto = fuori subito


def check_password(pw: str) -> bool:
    return hmac.compare_digest(pw.encode(), config.PASSWORD.encode())


def _who(ip: str) -> str:
    """Chi sta provando: l'indirizzo IPv4, oppure l'intera rete /64 per IPv6 (un dispositivo può cambiare
    indirizzo IPv6 quanto vuole all'interno della sua rete, e così aggirerebbe il limite)."""
    try:
        a = ipaddress.ip_address((ip or "").split("%")[0])
    except ValueError:
        return ip or "?"
    if isinstance(a, ipaddress.IPv6Address) and not a.ipv4_mapped:
        return str(ipaddress.ip_network(f"{a}/64", strict=False))
    return str(a.ipv4_mapped or a) if isinstance(a, ipaddress.IPv6Address) else str(a)


def too_many_fails(ip: str, now: float | None = None, proxied: bool = False) -> bool:
    now = now or time.time()
    if len(_fails) > 5000:                      # pulizia: niente memoria che cresce all'infinito
        for k in [k for k, v in _fails.items() if not v or now - v[-1] >= WINDOW]:
            _fails.pop(k, None)
    for key, limit in ((_who(ip), MAX_FAILS),) + (((PROXY_KEY, PROXY_MAX),) if proxied else ()):
        recent = [t for t in _fails.get(key, []) if now - t < WINDOW]
        _fails[key] = recent
        if len(recent) >= limit:
            return True
    return False


def record_fail(ip: str, proxied: bool = False) -> None:
    now = time.time()
    _fails.setdefault(_who(ip), []).append(now)
    if proxied:
        _fails.setdefault(PROXY_KEY, []).append(now)


def clear_fails(ip: str) -> None:
    _fails.pop(_who(ip), None)


def require_auth(request: Request) -> None:
    if not valid_token(request.cookies.get(COOKIE), ip=request.client.host if request.client else None):
        raise HTTPException(401, "Accesso richiesto")
    # protezione CSRF per le operazioni che modificano lo stato (oltre a SameSite=Strict)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "pi-dashboard":
        raise HTTPException(403, "Richiesta non valida")

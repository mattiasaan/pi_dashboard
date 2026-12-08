"""Login con password singola, cookie di sessione firmato (HMAC) e limite ai tentativi."""
import hashlib
import hmac
import time

from fastapi import HTTPException, Request

from . import config, twofa

COOKIE = "pidash_session"
_secret = b""
_fails: dict[str, list[float]] = {}
MAX_FAILS, WINDOW = 5, 300


def init(secret: str) -> None:
    global _secret
    _secret = secret.encode()


def make_token(device: str = "-", now: float | None = None) -> str:
    """Sessione firmata: scadenza e dispositivo. device: «-» (entrato senza verifica in due passaggi),
    l'id di un dispositivo ricordato, o «s~...» (verificato con il codice ma non ricordato)."""
    exp = int((now or time.time()) + config.SESSION_HOURS * 3600)
    payload = f"{exp}.{device}"
    sig = hmac.new(_secret, payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def token_device(token: str | None, now: float | None = None) -> str | None:
    """Il dispositivo della sessione se la firma è buona e non è scaduta, altrimenti None."""
    parts = (token or "").split(".")
    if len(parts) != 3:
        return None
    exp, dev, sig = parts
    if not exp.isdigit() or int(exp) < (now or time.time()) or not dev:
        return None
    good = hmac.new(_secret, f"{exp}.{dev}".encode(), hashlib.sha256).hexdigest()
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


def too_many_fails(ip: str, now: float | None = None) -> bool:
    now = now or time.time()
    recent = [t for t in _fails.get(ip, []) if now - t < WINDOW]
    _fails[ip] = recent
    return len(recent) >= MAX_FAILS


def record_fail(ip: str) -> None:
    _fails.setdefault(ip, []).append(time.time())


def clear_fails(ip: str) -> None:
    _fails.pop(ip, None)


def require_auth(request: Request) -> None:
    if not valid_token(request.cookies.get(COOKIE), ip=request.client.host if request.client else None):
        raise HTTPException(401, "Accesso richiesto")
    # protezione CSRF per le operazioni che modificano lo stato (oltre a SameSite=Strict)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "pi-dashboard":
        raise HTTPException(403, "Richiesta non valida")

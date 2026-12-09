import logging
import os
import re
import secrets
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import __version__, alerts, auth, backup, config, db, disks, docker_api, netguard, netsec, ports, report, system, twofa, updates
from .tgbot import bot as tgbot
from .collector import collector
from .monitor import MAX_CHECKS, MAX_PAUSE, diagnose, hint_for, monitor, paused, validate_check, validate_options
from .scheduler import next_runs, scheduler

log = logging.getLogger("pi-dashboard")
STATIC = Path(__file__).parent / "static"
RANGES = {"15m": 900, "1h": 3600, "6h": 6 * 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}


@asynccontextmanager
async def lifespan(app: FastAPI):
    secret = config.ensure_runtime()
    auth.init(secret)
    twofa.init(secret)
    db.init()
    db.add_event("info", "system", "Dashboard avviata")
    collector.start()
    monitor.start()
    scheduler.start()
    tgbot.start()
    yield
    tgbot.stop()
    scheduler.stop()
    monitor.stop()
    collector.stop()


app = FastAPI(title="Pi Dashboard", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
api_dep = [Depends(auth.require_auth)]
ALLOWED_NETS = netguard.parse_networks(config.ALLOWED_NETWORKS)


@app.middleware("http")
async def only_allowed_networks(request: Request, call_next):
    """Secondo livello oltre al bind: rifiuta chi non arriva dalle reti ammesse (ALLOWED_NETWORKS)."""
    ip = request.client.host if request.client else None
    server = (request.scope.get("server") or (None,))[0]
    if request.headers.get("tailscale-funnel-request"):
        # Tailscale Funnel pubblica la pagina su Internet: la dashboard non va mai esposta così
        return JSONResponse({"detail": "La dashboard non si apre tramite Tailscale Funnel"}, status_code=403)
    if not netguard.is_allowed(ip, ALLOWED_NETS) or not netguard.tailscale_path_ok(ip, server, ALLOWED_NETS):
        return JSONResponse({"detail": "Accesso non consentito da questa rete"}, status_code=403)
    return await call_next(request)


MAX_BODY = 1024 * 1024          # nessuna richiesta legittima della dashboard supera qualche KB


class BodyLimit:
    """Corpo delle richieste al massimo 1 MiB, anche senza login: una richiesta enorme non riempie la memoria."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in ("POST", "PUT", "PATCH", "DELETE"):
            h = dict(scope["headers"])
            length = h.get(b"content-length", b"")
            if b"chunked" in h.get(b"transfer-encoding", b"").lower():
                return await JSONResponse({"detail": "Indica la lunghezza della richiesta"}, status_code=411)(scope, receive, send)
            if length and (not length.isdigit() or int(length) > MAX_BODY):
                return await JSONResponse({"detail": "Richiesta troppo grande"}, status_code=413)(scope, receive, send)
        return await self.inner(scope, receive, send)


app.add_middleware(BodyLimit)


# Solo risorse della dashboard stessa: nessuno script o font esterno, nessun frame.
# Gli stili inline servono perché le barre e i grafici impostano larghezze e colori dal codice.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; manifest-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Content-Security-Policy", CSP)
    if request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ------------------------------------------------------------------ pagine / auth
@app.get("/", include_in_schema=False)
def index(request: Request):
    if not auth.valid_token(request.cookies.get(auth.COOKIE)):
        return RedirectResponse("/login")
    return FileResponse(STATIC / "index.html")


@app.get("/login", include_in_schema=False)
def login_page():
    return FileResponse(STATIC / "login.html")


class LoginIn(BaseModel):
    password: str


def _session(response: Response, device: str) -> None:
    response.set_cookie(auth.COOKIE, auth.make_token(device), max_age=config.SESSION_HOURS * 3600,
                        httponly=True, samesite="strict", secure=config.COOKIE_SECURE)


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    proxied = bool(request.headers.get("x-forwarded-for"))
    if auth.too_many_fails(ip, proxied=proxied):
        raise HTTPException(429, "Troppi tentativi. Riprova tra qualche minuto.")
    if not auth.check_password(body.password):
        auth.record_fail(ip, proxied)
        db.add_event("warn", "auth", f"Tentativo di accesso fallito da {ip}")
        raise HTTPException(401, "Password errata")
    auth.clear_fails(ip)
    if not twofa.active():
        _session(response, "-")
        return {"ok": True}
    dev = twofa.device_from_cookie(request.cookies.get(twofa.DEVICE_COOKIE))
    if dev:                                         # dispositivo già ricordato: basta la password
        db.device_touch(dev["id"], int(time.time()), ip)
        _session(response, dev["id"])
        return {"ok": True}
    try:
        ch = twofa.start(ip, request.headers.get("user-agent", ""))
    except RuntimeError as e:
        raise HTTPException(503, f"Non riesco a mandare il codice su Telegram: {e}. "
                                 "Per entrare senza codice metti TWOFA=false nel .env e riavvia la dashboard.") from None
    return {"ok": False, "twofa": True, "challenge": ch, "ttl": twofa.CODE_TTL, "remember_days": twofa.remember_days()}


class VerifyIn(BaseModel):
    challenge: str
    code: str
    remember: bool = True


@app.post("/api/login/verify")
def login_verify(body: VerifyIn, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    proxied = bool(request.headers.get("x-forwarded-for"))
    if auth.too_many_fails(ip, proxied=proxied):
        raise HTTPException(429, "Troppi tentativi. Riprova tra qualche minuto.")
    try:
        p = twofa.verify(body.challenge, body.code)
    except LookupError as e:
        raise HTTPException(410, str(e)) from None
    except ValueError as e:
        auth.record_fail(ip, proxied)
        db.add_event("warn", "auth", f"Codice di accesso sbagliato da {ip}")
        raise HTTPException(401, str(e)) from None
    auth.clear_fails(ip)
    if body.remember:
        dev = twofa.remember(p["name"], ip)
        response.set_cookie(twofa.DEVICE_COOKIE, twofa.device_cookie(dev), max_age=twofa.remember_days() * 86400,
                            httponly=True, samesite="strict", secure=config.COOKIE_SECURE)
        _session(response, dev)
        what = f"ricordato per {twofa.remember_days()} giorni"
    else:
        _session(response, "s~" + secrets.token_urlsafe(8))
        what = "solo per questa sessione"
    msg = f"Nuovo dispositivo autorizzato con il codice Telegram: {p['name']}, IP {ip} ({what})"
    db.add_event("info", "auth", msg)
    alerts.send_telegram(f"✅ Raspberry: {msg}")
    return {"ok": True}


class ResendIn(BaseModel):
    challenge: str


@app.post("/api/login/resend")
def login_resend(body: ResendIn):
    try:
        twofa.resend(body.challenge)
    except (LookupError, PermissionError) as e:
        raise HTTPException(410, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(503, f"Non riesco a mandare il codice su Telegram: {e}") from None
    return {"ok": True}


# ---- dispositivi ricordati
@app.get("/api/devices", dependencies=api_dep)
def devices_list(request: Request):
    current = auth.token_device(request.cookies.get(auth.COOKIE))
    return {"active": twofa.active(), "available": twofa.available(), "env": config.TWOFA,
            "telegram": alerts.telegram_enabled(), "setting": bool(alerts.load_settings().get("twofa", True)),
            "days": twofa.remember_days(), "current": current, "weak_password": len(config.PASSWORD) < 12,
            "devices": [{**d, "current": d["id"] == current} for d in db.device_list()]}


@app.delete("/api/devices/{dev_id}", dependencies=api_dep)
def devices_revoke(dev_id: str):
    d = db.device_get(dev_id)
    if not d or not db.device_delete(dev_id):
        raise HTTPException(404, "Dispositivo non trovato")
    db.add_event("info", "auth", f"Dispositivo revocato dalla dashboard: {d['name']}")
    return {"ok": True}


@app.post("/api/logout")
def logout(request: Request, response: Response):
    if request.headers.get("x-requested-with") != "pi-dashboard":     # niente uscite forzate da altri siti
        raise HTTPException(403, "Richiesta non valida")
    response.delete_cookie(auth.COOKIE)
    return {"ok": True}


def _trusted_device(dev: str | None) -> str:
    """Il dispositivo della sessione nuova, preso dai dati della dashboard e non copiato dal cookie ricevuto."""
    if dev and dev.startswith("s~"):                # verificato con il codice, non ricordato: un identificativo nuovo
        return "s~" + secrets.token_urlsafe(8)
    d = db.device_get(dev) if dev and dev != "-" else None
    return d["id"] if d else "-"                    # «-» vale solo se la verifica in due passaggi è spenta


@app.post("/api/sessions/revoke", dependencies=api_dep)
def sessions_revoke(request: Request, response: Response):
    """Chiude tutte le altre sessioni aperte (per esempio se temi che qualcuno abbia il tuo cookie)."""
    dev = _trusted_device(auth.token_device(request.cookies.get(auth.COOKIE)))
    auth.revoke_all()
    _session(response, dev)                         # questa resta aperta, con la chiave nuova
    db.add_event("warn", "auth", "Chiuse tutte le altre sessioni dalla dashboard")
    return {"ok": True}


@app.get("/api/health", include_in_schema=False)
def health():
    return {"ok": True}


# ------------------------------------------------------------------ metriche
@app.get("/api/live", dependencies=api_dep)
def live():
    snap = collector.latest or system.snapshot()
    return {**snap, "alerts": collector.engine.active_list(),
            "flags": collector.flags, "docker": config.DOCKER_ENABLED}


@app.get("/api/history", dependencies=api_dep)
def history(range: str = "1h"):
    if range not in RANGES:
        raise HTTPException(400, "Intervallo non valido")
    return db.history(RANGES[range])


@app.get("/api/history/containers", dependencies=api_dep)
def history_containers(range: str = "1h"):
    """CPU (% di un core, come docker stats) e memoria di ogni container nel tempo."""
    if range not in RANGES:
        raise HTTPException(400, "Intervallo non valido")
    return db.ctr_history(RANGES[range])


@app.get("/api/episodes", dependencies=api_dep)
def episodes_list(range: str = "24h"):
    """Episodi di CPU o memoria alte che toccano l'intervallo, con i processi responsabili."""
    if range not in RANGES:
        raise HTTPException(400, "Intervallo non valido")
    s = alerts.load_settings()
    return {"episodes": db.episodes(int(time.time()) - RANGES[range]),
            "settings": {k: s[k] for k in ("episodes", "ep_cpu", "ep_mem", "ep_minutes")}}


@app.get("/api/system", dependencies=api_dep)
def system_info():
    return {**system.system_info(), "version": __version__, "disks": system.disk_partitions(), "pi": collector.pi or system.pi_status(),
            "db": db.stats(), "features": {"docker": config.DOCKER_ENABLED, "power": config.POWER_ENABLED,
                                           "telegram": alerts.telegram_enabled()},
            "weak_password": len(config.PASSWORD) < 12,
            "retention_days": config.RETENTION_DAYS, "disk_forecast": db.disk_forecast()}


# ------------------------------------------------------------------ processi
@app.get("/api/processes", dependencies=api_dep)
def processes(sort: str = "cpu", limit: int = 80, q: str = ""):
    return {"processes": system.list_processes(sort, max(1, min(limit, 500)), q)}


@app.get("/api/processes/{pid}", dependencies=api_dep)
def process_detail(pid: int):
    import psutil
    try:
        return system.process_detail(pid)
    except psutil.NoSuchProcess:
        raise HTTPException(404, "Processo non trovato") from None


class SignalIn(BaseModel):
    signal: str


@app.post("/api/processes/{pid}/signal", dependencies=api_dep)
def process_signal(pid: int, body: SignalIn):
    import psutil
    try:
        name = system.signal_process(pid, body.signal.upper())
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except psutil.NoSuchProcess:
        raise HTTPException(404, "Processo non trovato") from None
    except psutil.AccessDenied:
        raise HTTPException(403, "Permesso negato") from None
    db.add_event("info", "process", f"Segnale {body.signal.upper()} inviato a {name} (PID {pid})")
    return {"ok": True, "name": name}


# ------------------------------------------------------------------ container
def _docker_guard(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except docker_api.DockerUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except RuntimeError as e:
        raise HTTPException(500, str(e)) from None


@app.get("/api/containers", dependencies=api_dep)
def containers(stats: int = 1):
    auto = db.get_setting("autorestart", {}) or {}
    lst = _docker_guard(docker_api.list_containers, bool(stats))
    for c in lst:
        c["autorestart"] = bool(auto.get(c["name"], {}).get("enabled"))
    return {"containers": lst}


def _forget_container(name: str) -> None:
    """Dopo la rimozione di un container non resta traccia di lui nelle impostazioni né nello stato osservato."""
    auto = db.get_setting("autorestart", {}) or {}
    if auto.pop(name, None) is not None:
        db.set_setting("autorestart", auto)
    collector.expected_stops.discard(name)
    collector._ctr_state.pop(name, None)


@app.post("/api/containers/{name}/{act}", dependencies=api_dep)
def container_action(name: str, act: str):
    if act not in ("start", "stop", "restart", "remove"):
        raise HTTPException(400, "Azione non valida")
    if act in ("stop", "restart"):
        collector.expected_stops.add(name)
    real = _docker_guard(docker_api.action, name, act)
    label = {"start": "avviato", "stop": "fermato", "restart": "riavviato", "remove": "rimosso"}[act]
    db.add_event("info", "container", f"Container «{real}» {label} dalla dashboard")
    collector._last_containers = 0  # aggiorna subito lo stato osservato
    if act == "start":
        collector.expected_stops.discard(name)
    if act == "remove":
        _forget_container(real)
    return {"ok": True}


@app.get("/api/containers/{name}/logs", dependencies=api_dep)
def container_logs(name: str, tail: int = 200):
    return {"logs": _docker_guard(docker_api.logs, name, tail)}


class AutoRestartIn(BaseModel):
    enabled: bool


@app.put("/api/containers/{name}/autorestart", dependencies=api_dep)
def container_autorestart(name: str, body: AutoRestartIn):
    if not name or len(name) > 128:
        raise HTTPException(400, "Nome non valido")
    auto = db.get_setting("autorestart", {}) or {}
    if body.enabled:
        auto[name] = {"enabled": True}
    else:
        auto.pop(name, None)
    db.set_setting("autorestart", auto)
    db.add_event("info", "container", f"Riavvio automatico di «{name}» {'attivato' if body.enabled else 'disattivato'}")
    return {"ok": True, "enabled": body.enabled}


@app.get("/api/containers/{name}/details", dependencies=api_dep)
def container_details(name: str):
    return _docker_guard(docker_api.details, name)


class BulkIn(BaseModel):
    action: str
    names: list[str]


@app.post("/api/containers-bulk", dependencies=api_dep)
def containers_bulk(body: BulkIn):
    if body.action not in ("start", "stop", "restart", "remove"):
        raise HTTPException(400, "Azione non valida")
    if not 1 <= len(body.names) <= 50:
        raise HTTPException(400, "Seleziona da 1 a 50 container")
    results = []
    for name in body.names:
        if body.action in ("stop", "restart"):
            collector.expected_stops.add(name)
        try:
            real = docker_api.action(name, body.action)
            if body.action == "remove":
                _forget_container(real)
            results.append({"name": real, "ok": True})
        except docker_api.DockerUnavailable as e:
            raise HTTPException(503, str(e)) from None
        except (LookupError, PermissionError, RuntimeError, ValueError) as e:
            collector.expected_stops.discard(name)
            # Al browser va solo un testo fisso: i dettagli dell'errore (percorsi, risposte di Docker) restano nel log.
            if isinstance(e, LookupError):
                why = "Container non trovato"
            elif isinstance(e, PermissionError):
                why = "Non posso modificare la dashboard da sé stessa"
            elif isinstance(e, ValueError):
                why = "Ferma il container prima di rimuoverlo" if body.action == "remove" else "Operazione non valida"
            else:
                log.warning("Operazione %s su %s non riuscita: %s", body.action, name, e)
                why = "Docker non ha eseguito l'operazione (dettagli nei log)"
            results.append({"name": name, "ok": False, "error": why})
    done = [r["name"] for r in results if r["ok"]]
    if done:
        label = {"start": "avviati", "stop": "fermati", "restart": "riavviati", "remove": "rimossi"}[body.action]
        db.add_event("info", "container", f"Container {label} dalla dashboard: {', '.join(done)}")
    collector._last_containers = 0
    return {"results": results}


@app.get("/api/docker/usage", dependencies=api_dep)
def docker_usage():
    return _docker_guard(docker_api.usage)


class PruneIn(BaseModel):
    what: str


@app.post("/api/docker/prune", dependencies=api_dep)
def docker_prune(body: PruneIn):
    r = _docker_guard(docker_api.prune, body.what)
    what = "immagini senza nome" if body.what == "images" else "cache di build"
    db.add_event("info", "container", f"Pulizia Docker ({what}): liberati {r['reclaimed']} byte")
    return r


# ------------------------------------------------------------------ aggiornamenti dei progetti e del sistema
@app.get("/api/updates", dependencies=api_dep)
def updates_overview():
    return updates.overview()


@app.post("/api/updates/scan", dependencies=api_dep)
def updates_scan():
    if not config.DOCKER_ENABLED:
        raise HTTPException(503, "Docker disabilitato")
    return {"ok": True, "started": updates.scan_async()}


class UpdateIn(BaseModel):
    action: str = "full"
    git: bool = True
    images: bool = True
    build: bool = True


@app.post("/api/updates/projects/{name}", dependencies=api_dep)
def updates_start(name: str, body: UpdateIn):
    try:
        job = updates.start_action(name, body.action, body.git, body.images, body.build)
    except docker_api.DockerUnavailable as e:
        raise HTTPException(503, str(e)) from None
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except PermissionError as e:
        raise HTTPException(403, str(e)) from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    except updates.Busy as e:
        raise HTTPException(409, str(e)) from None
    except RuntimeError as e:
        log.warning("Aggiornamento di %s non avviato: %s", name, e)
        raise HTTPException(500, "Docker non ha avviato l'aggiornamento (dettagli nei log)") from None
    return {"ok": True, "job": job}


@app.get("/api/updates/jobs/{name}", dependencies=api_dep)
def updates_job(name: str):
    try:
        return updates.job_log(name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None


# ------------------------------------------------------------------ riepilogo, ore silenziose e backup
def _local(ts) -> dict | None:
    """Un istante nell'ora del Raspberry, in pezzi: la pagina lo scrive così anche se il browser è in un altro fuso."""
    if not ts:
        return None
    t = datetime.fromtimestamp(ts, system.local_tz())
    return {"wd": t.weekday(), "d": t.day, "m": t.month, "y": t.year, "hm": t.strftime("%H:%M")}


@app.get("/api/schedule", dependencies=api_dep)
def schedule_info():
    s = alerts.load_settings()
    now = time.time()
    nxt = next_runs(s, now)
    last_b, last_s = backup.last(), db.get_setting(report.LAST_KEY, None)
    return {"settings": {k: s[k] for k in ("summary", "summary_day", "summary_time", "quiet", "quiet_start", "quiet_end", "backup")},
            "next": {k: _local(v) for k, v in nxt.items()}, "tz": system.tz_name(),
            "local_time": datetime.fromtimestamp(now, system.local_tz()).strftime("%H:%M"),
            "quiet_now": alerts.quiet_now(s, now), "telegram": alerts.telegram_enabled(), "webhook": alerts.webhook_enabled(),
            "backups": [{**x, "local": _local(x["ts"])} for x in backup.list_backups()],
            "backup_last": {**last_b, "local": _local(last_b["ts"])} if last_b else None, "backup_dir": str(config.BACKUP_DIR),
            "summary_last": {**last_s, "local": _local(last_s["ts"])} if last_s else None}


# ------------------------------------------------------------------ sicurezza della rete di casa
_MAC = re.compile(r"[0-9a-f]{2}(:[0-9a-f]{2}){5}")


@app.get("/api/security", dependencies=api_dep)
def security_overview():
    return netsec.overview()


@app.post("/api/security/scan", dependencies=api_dep)
def security_scan():
    return {"ok": True, "started": netsec.scan_lan_async()}


class DeviceIn(BaseModel):
    label: str | None = None
    known: bool | None = None


@app.put("/api/security/devices/{mac}", dependencies=api_dep)
def security_device(mac: str, body: DeviceIn):
    mac = mac.lower()
    if not _MAC.fullmatch(mac) or (body.label is not None and len(body.label) > 40):
        raise HTTPException(400, "Dati non validi")
    if not db.lan_update(mac, known=body.known, label=" ".join(body.label.split()) if body.label is not None else None):
        raise HTTPException(404, "Dispositivo non trovato")
    return {"ok": True}


@app.delete("/api/security/devices/{mac}", dependencies=api_dep)
def security_device_forget(mac: str):
    if not db.lan_delete(mac.lower()):
        raise HTTPException(404, "Dispositivo non trovato")
    return {"ok": True}


class PortAckIn(BaseModel):
    key: str


@app.post("/api/security/ports/ack", dependencies=api_dep)
def security_port_ack(body: PortAckIn):
    return {"ok": True, "message": netsec.port_ack(body.key[:20])}


# ------------------------------------------------------------------ dischi: salute e spazio
@app.get("/api/disks", dependencies=api_dep)
def disks_overview():
    return disks.overview()


@app.post("/api/disks/smart", dependencies=api_dep)
def disks_smart():
    return {"ok": True, "started": disks.smart_async()}


@app.post("/api/disks/space", dependencies=api_dep)
def disks_space():
    if not config.DOCKER_ENABLED:
        raise HTTPException(503, "Docker disabilitato")
    return {"ok": True, "started": disks.space_async(True)}


@app.get("/api/telegram", dependencies=api_dep)
def telegram_status():
    return {**tgbot.status(), "configured": alerts.telegram_enabled(), "env": config.TELEGRAM_COMMANDS,
            "setting": bool(alerts.load_settings().get("tg_commands", True))}


@app.post("/api/summary/send", dependencies=api_dep)
def summary_send():
    return report.send("manual")


@app.post("/api/backups", dependencies=api_dep)
def backups_run():
    res = backup.run("manuale")
    if not res["ok"]:
        raise HTTPException(500, f"Backup non riuscito: {res['error']}")
    return res


@app.get("/api/backups/{name}", dependencies=api_dep)
def backups_download(name: str):
    try:
        path = backup.path_for(name)
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    return FileResponse(path, media_type="application/gzip", filename=path.name)


# ------------------------------------------------------------------ porte e link (Tailscale Serve/Funnel)
@app.get("/api/ports", dependencies=api_dep)
def ports_overview(refresh: int = 0):
    return ports.overview(force=bool(refresh))


class PortUserIn(BaseModel):
    key: str
    project: str = ""
    note: str = ""
    url: str = ""
    target: str = ""
    hidden: bool = False
    manual: bool = False
    funnel: bool = False


@app.put("/api/ports/user", dependencies=api_dep)
def ports_user_save(body: PortUserIn):
    try:
        key = ports.save_user(body.model_dump())
    except ValueError as e:
        raise HTTPException(400, str(e)) from None
    return {"ok": True, "key": key}


@app.delete("/api/ports/user", dependencies=api_dep)
def ports_user_delete(key: str):
    if not ports.delete_user(key):
        raise HTTPException(404, "Voce non trovata")
    return {"ok": True}


# ------------------------------------------------------------------ monitor di raggiungibilità
def _check_out(c: dict, now: int) -> dict:
    hist = db.check_results(c["id"], 60)
    st = monitor.state.get(c["id"]) or {}
    last = hist[-1] if hist else {}
    if st:
        ok = st.get("ok")
    elif last:
        ok = bool(last["ok"])
    else:
        ok = None
    return {**c, "enabled": bool(c["enabled"]), "ok": ok, "paused": paused(c, now),
            "ms": st.get("ms", last.get("ms")), "err": st.get("err", last.get("err")), "slow": bool(st.get("slow")),
            "hint": hint_for(st.get("err", last.get("err"))) if ok is False else None, "detail": st.get("detail"),
            "last": st.get("ts", last.get("ts")), "down": bool(st.get("down")), "cert_days": st.get("cert_days"),
            "uptime24h": db.check_uptime(c["id"], now - 86400), "uptime7d": db.check_uptime(c["id"], now - 7 * 86400),
            "history": [{"ts": r["ts"], "ok": bool(r["ok"]), "ms": r["ms"]} for r in hist]}


@app.get("/api/checks", dependencies=api_dep)
def checks_list():
    now = int(time.time())
    return {"checks": [_check_out(c, now) for c in db.list_checks()], "max": MAX_CHECKS}


class CheckIn(BaseModel):
    name: str
    kind: str
    target: str
    interval: int = 60
    options: dict = {}


def _validated(body: CheckIn):
    try:
        name, kind, target, interval = validate_check(body.name, body.kind, body.target, body.interval)
        return name, kind, target, interval, validate_options(kind, body.options)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.post("/api/checks", dependencies=api_dep)
def checks_add(body: CheckIn):
    if len(db.list_checks()) >= MAX_CHECKS:
        raise HTTPException(400, f"Massimo {MAX_CHECKS} controlli")
    name, kind, target, interval, opts = _validated(body)
    cid = db.add_check(name, kind, target, interval, opts)
    monitor.run_now(cid)
    return {"id": cid}


@app.put("/api/checks/{check_id}", dependencies=api_dep)
def checks_update(check_id: int, body: CheckIn):
    name, kind, target, interval, opts = _validated(body)
    if not db.update_check(check_id, name, kind, target, interval, opts):
        raise HTTPException(404, "Controllo non trovato")
    monitor.forget(check_id)
    monitor.run_now(check_id)
    return {"ok": True}


@app.get("/api/checks/{check_id}", dependencies=api_dep)
def checks_detail(check_id: int, hours: int = 24):
    c = next((c for c in db.list_checks() if c["id"] == check_id), None)
    if not c:
        raise HTTPException(404, "Controllo non trovato")
    now = int(time.time())
    hours = min(max(hours, 1), 24 * 7)
    pts = db.check_latency(check_id, now - hours * 3600)
    step = max(1, len(pts) // 600)                      # al massimo ~600 punti nel grafico
    return {**_check_out(c, now), "points": [[p["ts"], p["ok"], p["ms"]] for p in pts[::step]],
            "incidents": db.incidents(check_id, 15), "stats": db.check_stats(check_id, now - hours * 3600),
            "hours": hours}


@app.delete("/api/checks/{check_id}", dependencies=api_dep)
def checks_delete(check_id: int):
    if not db.delete_check(check_id):
        raise HTTPException(404, "Controllo non trovato")
    monitor.forget(check_id)
    return {"ok": True}


class EnabledIn(BaseModel):
    enabled: bool


@app.post("/api/checks/{check_id}/enabled", dependencies=api_dep)
def checks_enabled(check_id: int, body: EnabledIn):
    if not db.set_check_enabled(check_id, body.enabled):
        raise HTTPException(404, "Controllo non trovato")
    return {"ok": True}


@app.post("/api/checks/{check_id}/run", dependencies=api_dep)
def checks_run(check_id: int):
    if not any(c["id"] == check_id for c in db.list_checks()):
        raise HTTPException(404, "Controllo non trovato")
    monitor.run_now(check_id)
    return {"ok": True}


@app.post("/api/checks/{check_id}/diagnose", dependencies=api_dep)
def checks_diagnose(check_id: int):
    """Diagnosi passo per passo (nome, connessione, certificato, risposta) per capire perché non risponde."""
    c = next((c for c in db.list_checks() if c["id"] == check_id), None)
    if not c:
        raise HTTPException(404, "Controllo non trovato")
    return diagnose(c)


@app.post("/api/checks-run", dependencies=api_dep)
def checks_run_all():
    return {"ok": True, "count": monitor.run_all()}


class PauseIn(BaseModel):
    ids: list[int]
    minutes: int          # 0 = riprendi subito


@app.post("/api/checks-pause", dependencies=api_dep)
def checks_pause(body: PauseIn):
    """Manutenzione: niente controlli né avvisi per un po' (per esempio durante un aggiornamento)."""
    if not 1 <= len(body.ids) <= MAX_CHECKS:
        raise HTTPException(400, "Nessun controllo indicato")
    if not 0 <= body.minutes * 60 <= MAX_PAUSE:
        raise HTTPException(400, "La manutenzione può durare al massimo 7 giorni")
    now = int(time.time())
    until = now + body.minutes * 60 if body.minutes else None
    names = {c["id"]: c["name"] for c in db.list_checks()}
    done = [names[i] for i in dict.fromkeys(body.ids) if i in names and db.set_check_pause(i, until)]
    if not done:
        raise HTTPException(404, "Controllo non trovato")
    if not until:                                   # riprende: si controlla subito
        for i in body.ids:
            monitor.last_run.pop(i, None)
    who = ", ".join(f"«{n}»" for n in done)
    db.add_event("info", "monitor", f"{who} in manutenzione per {_minutes_text(body.minutes)}"
                 if until else f"Fine della manutenzione per {who}")
    return {"ok": True, "paused_until": until}


def _minutes_text(m: int) -> str:
    """Una durata scritta come la direbbe una persona (il fuso orario del container può non essere quello di casa)."""
    if m % 1440 == 0:
        return "1 giorno" if m == 1440 else f"{m // 1440} giorni"
    if m % 60 == 0:
        return "1 ora" if m == 60 else f"{m // 60} ore"
    return f"{m} minuti"


# ------------------------------------------------------------------ pagina di stato (opzionale)
@app.get("/api/status", include_in_schema=False)
def public_status():
    if not config.STATUS_PAGE:
        raise HTTPException(404, "Pagina di stato non attiva")
    now = int(time.time())
    items = []
    for c in db.list_checks():
        if not c["enabled"] or not c["opts"].get("public"):
            continue
        o = _check_out(c, now)
        items.append({"name": c["name"], "ok": o["ok"], "ms": o["ms"], "paused": o["paused"], "uptime24h": o["uptime24h"],
                      "uptime7d": o["uptime7d"], "last": o["last"],
                      "history": [{"ts": h["ts"], "ok": h["ok"]} for h in o["history"][-40:]]})
    return {"title": config.STATUS_TITLE, "checks": items,
            "all_ok": bool(items) and all(i["ok"] for i in items), "now": now}


@app.get("/status", include_in_schema=False)
def status_page():
    if not config.STATUS_PAGE:
        raise HTTPException(404, "Pagina di stato non attiva")
    return FileResponse(STATIC / "status.html")


# ------------------------------------------------------------------ backup database
@app.get("/api/db/download", dependencies=api_dep)
def db_download():
    fd, tmp = tempfile.mkstemp(prefix="backup-", suffix=".db", dir=config.DATA_DIR)
    os.close(fd)
    db.backup_to(tmp)
    name = time.strftime("raspberry-%Y%m%d-%H%M.db")
    return FileResponse(tmp, media_type="application/octet-stream", filename=name,
                        background=BackgroundTask(os.unlink, tmp))


# ------------------------------------------------------------------ alimentazione
class PowerIn(BaseModel):
    action: str
    password: str


@app.post("/api/power", dependencies=api_dep)
def power(body: PowerIn):
    if not config.POWER_ENABLED:
        raise HTTPException(403, "Funzione disabilitata")
    if body.action not in ("reboot", "shutdown"):
        raise HTTPException(400, "Azione non valida")
    if not auth.check_password(body.password):
        # 403 e non 401: 401 significa "sessione scaduta" per il frontend
        raise HTTPException(403, "Password errata")
    label = "Riavvio" if body.action == "reboot" else "Spegnimento"
    db.add_event("warn", "power", f"{label} del Raspberry richiesto dalla dashboard")
    _docker_guard(docker_api.reboot_host, body.action)
    return {"ok": True}


# ------------------------------------------------------------------ personalizzazione delle pagine (uguale su ogni dispositivo)
LAYOUT_PAGES = ("panoramica", "storico", "monitor")
_LAYOUT_ID = re.compile(r"[^\x00-\x1f<>\"]{1,100}")      # anche i nomi dei progetti, con spazi e accenti


class LayoutIn(BaseModel):
    page: str
    order: list[str] = []
    size: dict[str, int] = {}
    hidden: list[str] = []
    options: dict[str, bool] = {}


@app.get("/api/layout", dependencies=api_dep)
def layout_get():
    return db.get_setting("layout", {}) or {}


@app.put("/api/layout", dependencies=api_dep)
def layout_put(body: LayoutIn):
    """Ordine delle schede, grandezza (1 = normale, 2 = larga) e schede nascoste di una pagina. Vuoto = predefinito."""
    if body.page not in LAYOUT_PAGES:
        raise HTTPException(400, "Pagina non valida")
    ids = body.order + body.hidden + list(body.size)
    if len(body.order) > 300 or len(body.hidden) > 300 or len(body.size) > 300 or not all(_LAYOUT_ID.fullmatch(i) for i in ids):
        raise HTTPException(400, "Disposizione non valida")
    if any(v not in (1, 2) for v in body.size.values()) or len(body.options) > 10:
        raise HTTPException(400, "Disposizione non valida")
    lay = db.get_setting("layout", {}) or {}
    lay[body.page] = {"order": list(dict.fromkeys(body.order)), "size": dict(body.size),
                      "hidden": list(dict.fromkeys(body.hidden)),
                      "options": {k: bool(v) for k, v in body.options.items() if _LAYOUT_ID.fullmatch(k)}}
    db.set_setting("layout", lay)
    return lay


@app.delete("/api/layout/{page}", dependencies=api_dep)
def layout_reset(page: str):
    lay = db.get_setting("layout", {}) or {}
    lay.pop(page, None)
    db.set_setting("layout", lay)
    return lay


# ------------------------------------------------------------------ impostazioni / eventi
@app.get("/api/settings", dependencies=api_dep)
def get_settings():
    return {"alerts": alerts.load_settings(), "telegram_configured": alerts.telegram_enabled(),
            "webhook_configured": alerts.webhook_enabled()}


@app.put("/api/settings", dependencies=api_dep)
def put_settings(body: dict):
    try:
        clean = alerts.validate_settings(body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from None
    merged = {**alerts.load_settings(), **clean}
    if merged["temp_warn"] >= merged["temp_crit"]:
        raise HTTPException(400, "La soglia di avviso deve essere minore di quella critica")
    db.set_setting("alerts", merged)
    return {"alerts": merged}


@app.post("/api/settings/test-webhook", dependencies=api_dep)
def test_webhook():
    if not alerts.webhook_enabled():
        raise HTTPException(400, "Webhook non configurato")
    alerts.send_webhook("info", "alert", "Messaggio di prova dalla dashboard del Raspberry", int(time.time()))
    return {"ok": True}


@app.post("/api/settings/test-telegram", dependencies=api_dep)
def test_telegram():
    if not alerts.telegram_enabled():
        raise HTTPException(400, "Telegram non configurato (vedi .env)")
    alerts.send_telegram("✅ Messaggio di prova dalla dashboard del Raspberry")
    return {"ok": True}


def _event_filter(level: str | None, kind: str | None) -> tuple[str | None, str | None]:
    return level if level in ("info", "warn", "crit") else None, kind if kind and kind.isalpha() else None


@app.get("/api/events", dependencies=api_dep)
def events(limit: int = 200, level: str | None = None, kind: str | None = None):
    return {"events": db.events(max(1, min(limit, 1000)), *_event_filter(level, kind))}


@app.delete("/api/events", dependencies=api_dep)
def events_delete(level: str | None = None, kind: str | None = None):
    """Svuota il registro (o solo gli eventi del filtro). Resta una riga che dice chi l'ha svuotato e quando."""
    lvl, knd = _event_filter(level, kind)
    n = db.delete_events(lvl, knd)
    what = "" if not (lvl or knd) else " (solo quelli del filtro)"
    db.add_event("info", "system", f"{'Cancellato 1 evento' if n == 1 else f'Cancellati {n} eventi'} dalla dashboard{what}")
    return {"ok": True, "deleted": n}

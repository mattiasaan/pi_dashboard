"""Monitor di raggiungibilità (stile "uptime robot"): controlli HTTP e TCP con storico, uptime, incidenti e avvisi."""
import json
import logging
import re
import socket
import ssl
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, NamedTuple
from urllib.parse import urlparse

import httpx

from . import alerts, db

log = logging.getLogger("monitor")

KINDS = ("http", "tcp")
MAX_CHECKS = 50
MIN_INTERVAL, MAX_INTERVAL = 15, 3600
RETRY_DELAY = 30            # dopo un errore si ricontrolla prima, senza aspettare l'intervallo intero
CERT_RECHECK = 3600         # il certificato si legge al massimo una volta all'ora
MAX_BODY = 1_000_000        # byte di risposta letti per parola chiave e JSON

# Valori che un endpoint di salute usa di solito per dire "tutto bene"
HEALTHY = {"ok", "up", "healthy", "pass", "passing", "true", "alive", "ready", "running", "green", "online"}
LEGACY_EXPECT = "200-499"   # controlli creati prima delle opzioni: giù solo con un errore 5xx
DEFAULTS = {"method": "GET", "expect_status": "200-399", "keyword": "", "json_path": "", "json_equals": "",
            "headers": {}, "timeout": 10, "verify_tls": True, "ssl_warn_days": 14, "retries": 2, "public": False,
            "group": "", "slow_ms": 0, "notify": True}
MAX_PAUSE = 7 * 86400       # manutenzione al massimo per una settimana


class Result(NamedTuple):
    ok: bool
    ms: float | None
    err: str | None
    cert_days: int | None = None
    detail: dict | None = None      # per capire un errore: codice HTTP, indirizzo finale, inizio della risposta...


# ------------------------------------------------------------------ validazione
def parse_status_spec(spec: str) -> list[tuple[int, int]]:
    """'200-399,404' -> [(200, 399), (404, 404)]"""
    out = []
    if len(spec or "") > 100:
        raise ValueError("Codici attesi troppo lunghi")
    for part in re.split(r"[,\s]+", (spec or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{3})(?:-(\d{3}))?", part)
        if not m:
            raise ValueError("Codici attesi non validi: usa per esempio 200-399 oppure 200,204")
        lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
        if not (100 <= lo <= hi <= 599):
            raise ValueError("Codici attesi non validi: devono essere tra 100 e 599")
        out.append((lo, hi))
    if not out:
        raise ValueError("Indica almeno un codice atteso (per esempio 200-399)")
    return out


def validate_check(name: str, kind: str, target: str, interval: int) -> tuple[str, str, str, int]:
    name, target = (name or "").strip(), (target or "").strip()
    if not 1 <= len(name) <= 40:
        raise ValueError("Il nome deve avere da 1 a 40 caratteri")
    if kind not in KINDS:
        raise ValueError("Tipo non valido")
    if not MIN_INTERVAL <= int(interval) <= MAX_INTERVAL:
        raise ValueError(f"L'intervallo deve essere tra {MIN_INTERVAL} e {MAX_INTERVAL} secondi")
    if kind == "http":
        u = urlparse(target)
        if u.scheme not in ("http", "https") or not u.hostname:
            raise ValueError("Indirizzo non valido: deve iniziare con http:// o https://")
    else:
        # Niente espressioni regolari sul testo scritto dall'utente: si taglia con rpartition e si controlla ogni parte.
        host, _, port = target[:300].rpartition(":")
        if host.startswith("[") and host.endswith("]"):
            host = host[1:-1]
        valid_host = 0 < len(host) <= 253 and all(c.isascii() and (c.isalnum() or c in "._:-") for c in host)
        if len(target) > 300 or not valid_host or not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
            raise ValueError("Indirizzo non valido: usa il formato host:porta")
    return name, kind, target, int(interval)


def _int_in(v, lo: int, hi: int, label: str) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"{label}: numero non valido") from None
    if not lo <= n <= hi:
        raise ValueError(f"{label} deve essere tra {lo} e {hi}")
    return n


def validate_options(kind: str, opts: dict | None) -> dict:
    """Ripulisce e controlla le opzioni. Ritorna solo quelle valide, con i valori predefiniti completati."""
    o = {**DEFAULTS, **{k: v for k, v in (opts or {}).items() if k in DEFAULTS}}
    group = " ".join(str(o["group"] or "").split())
    if len(group) > 40:
        raise ValueError("Il nome del progetto può avere al massimo 40 caratteri")
    out: dict = {"retries": _int_in(o["retries"], 1, 5, "Tentativi prima dell'avviso"),
                 "timeout": _int_in(o["timeout"], 1, 30, "Timeout"), "public": bool(o["public"]),
                 "group": group, "notify": bool(o["notify"]),
                 "slow_ms": _int_in(o["slow_ms"] or 0, 0, 60000, "Soglia di risposta lenta")}
    if kind == "tcp":
        return out
    method = str(o["method"]).upper()
    if method not in ("GET", "HEAD"):
        raise ValueError("Metodo non valido: usa GET o HEAD")
    parse_status_spec(str(o["expect_status"]))
    keyword, jpath, jeq = str(o["keyword"]), str(o["json_path"]).strip(), str(o["json_equals"]).strip()
    if len(keyword) > 100 or len(jpath) > 60 or len(jeq) > 40:
        raise ValueError("Parola chiave, percorso o valore JSON troppo lunghi")
    if jpath and not re.fullmatch(r"[A-Za-z0-9_\-]+(\.[A-Za-z0-9_\-]+)*", jpath):
        raise ValueError("Percorso JSON non valido: usa per esempio status oppure data.db.status")
    if method == "HEAD" and (keyword or jpath):
        raise ValueError("Con HEAD non c'è un corpo da controllare: usa GET")
    headers = o["headers"] or {}
    if not isinstance(headers, dict) or len(headers) > 5:
        raise ValueError("Al massimo 5 intestazioni")
    clean = {}
    for k, v in headers.items():
        k, v = str(k).strip(), str(v).strip()
        if not k and not v:
            continue
        if not re.fullmatch(r"[A-Za-z0-9\-]{1,40}", k) or len(v) > 300 or re.search(r"[\r\n]", v):
            raise ValueError("Intestazione non valida")
        clean[k] = v
    out.update(method=method, expect_status=str(o["expect_status"]).strip(), keyword=keyword,
               json_path=jpath, json_equals=jeq, headers=clean, verify_tls=bool(o["verify_tls"]),
               ssl_warn_days=_int_in(o["ssl_warn_days"], 0, 90, "Avviso certificato"))
    return out


# ------------------------------------------------------------------ esecuzione
def _json_get(data, path: str):
    for part in path.split("."):
        if isinstance(data, dict) and part in data:
            data = data[part]
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            raise KeyError(part)
    return data


def cert_days_left(host: str, port: int, timeout: float = 5.0) -> int | None:
    """Giorni mancanti alla scadenza del certificato (None se non leggibile)."""
    try:
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2          # niente TLS 1.0 e 1.1
        with socket.create_connection((host, port), timeout=timeout) as raw:
            with ctx.wrap_socket(raw, server_hostname=host) as tls:
                cert = tls.getpeercert()
        return int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
    except (OSError, ssl.SSLError, KeyError, ValueError):
        return None


def _read_body(r: httpx.Response) -> bytes:
    buf = bytearray()
    for chunk in r.iter_bytes():
        buf += chunk
        if len(buf) >= MAX_BODY:
            break
    return bytes(buf)


def _http(target: str, opts: dict, timeout: float, check_cert: bool) -> Result:
    spec = parse_status_spec(opts.get("expect_status") or LEGACY_EXPECT)
    keyword, jpath = opts.get("keyword", ""), opts.get("json_path", "")
    method = "GET" if (keyword or jpath) else opts.get("method", "GET")
    headers = {"User-Agent": "pi-dashboard-monitor/2", **opts.get("headers", {})}
    t0 = time.perf_counter()
    with httpx.Client(timeout=timeout, follow_redirects=True, max_redirects=5,
                      verify=opts.get("verify_tls", True)) as cl:
        with cl.stream(method, target, headers=headers) as r:
            code = r.status_code
            status_ok = any(lo <= code <= hi for lo, hi in spec)
            # il corpo serve per parola chiave e JSON, e per mostrare cosa ha risposto quando qualcosa non va
            body = _read_body(r) if (keyword or jpath or not status_ok) and method != "HEAD" else b""
            ms = round((time.perf_counter() - t0) * 1000, 1)
            detail = {"status": code, "url": str(r.url), "redirects": len(r.history),
                      "content_type": r.headers.get("content-type", ""), "server": r.headers.get("server", "")}
    err = None
    if not any(lo <= code <= hi for lo, hi in spec):
        err = f"HTTP {code} (atteso {opts.get('expect_status') or LEGACY_EXPECT})"
    elif keyword and keyword not in body.decode("utf-8", "replace"):
        err = f"Parola «{keyword}» non trovata nella risposta"
    elif jpath:
        try:
            val = _json_get(json.loads(body.decode("utf-8", "replace")), jpath)
        except ValueError:
            err = "La risposta non è JSON"
        except KeyError:
            err = f"Campo JSON «{jpath}» non trovato"
        else:
            want = opts.get("json_equals", "")
            shown = json.dumps(val, ensure_ascii=False) if not isinstance(val, str) else val
            good = str(val).strip().lower() == want.lower() if want else str(val).strip().lower() in HEALTHY
            if isinstance(val, bool) and not want:
                good = val
            if not good:
                err = f"{jpath} = {shown[:40]}" + (f" (atteso {want})" if want else "")
    days = None
    u = urlparse(target)
    if check_cert and u.scheme == "https" and opts.get("verify_tls", True) and opts.get("ssl_warn_days", 0):
        days = cert_days_left(u.hostname, u.port or 443, min(timeout, 5))
    if err:
        detail["body"] = body[:3000].decode("utf-8", "replace")
    return Result(err is None, ms, err, days, detail)


def run_check(kind: str, target: str, timeout: float | None = None, opts: dict | None = None,
              check_cert: bool = False) -> Result:
    """Esegue un controllo. Ritorna (riuscito, millisecondi, errore, giorni al certificato)."""
    opts = opts or {}
    timeout = float(timeout if timeout is not None else opts.get("timeout", 5))
    t0 = time.perf_counter()
    try:
        if kind == "http":
            return _http(target, opts, timeout, check_cert)
        host, port = target.rsplit(":", 1)
        with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
            pass
        return Result(True, round((time.perf_counter() - t0) * 1000, 1), None)
    except (httpx.HTTPError, OSError) as e:
        text, key = describe_error(e)
        _log_raw(target, key, e)
        return Result(False, None, text, None, {})


# ------------------------------------------------------------------ spiegazione degli errori e diagnosi
HINTS = [
    (r"^HTTP 5\d\d", "http5"), (r"^HTTP 404", "http404"), (r"^HTTP 40[13]", "http401"), (r"^HTTP 3\d\d", "http3"),
    (r"^HTTP 4\d\d", "http4"), (r"^Parola", "keyword"), (r"non è JSON", "notjson"), (r"^Campo JSON", "jsonfield"),
    (r"getaddrinfo|Name or service not known|nodename nor servname|name resolution|No address associated|"
     r"Name does not resolve|\[Errno -[235]\]|11001", "dns"),
    (r"refused|Errno 111|10061", "refused"),
    (r"No route to host|Errno 113|unreachable|Errno 101|10051|10065", "unreachable"),
    (r"CERTIFICATE_VERIFY_FAILED|certificate verify failed|SSL:|TLSV1_ALERT|WRONG_VERSION_NUMBER", "tls"),
    (r"reset|RemoteProtocolError|Server disconnected|EOF occurred", "reset"),
    (r"timed out|timeout|Errno 110|10060", "timeout"),
    (r" = ", "jsonvalue"),
]
HINT_TEXT = {
    "dns": "Il nome non diventa un indirizzo (DNS). Controlla di averlo scritto giusto. Se finisce in .ts.net serve "
           "Tailscale attivo sul Raspberry con MagicDNS acceso; se è un nome della rete di casa, il router potrebbe non conoscerlo.",
    "refused": "Il dispositivo risponde, ma su quella porta non c'è nessun servizio in ascolto: il programma o il container "
               "è fermo, oppure ascolta su un'altra porta o solo su 127.0.0.1.",
    "timeout": "Nessuna risposta in tempo: il dispositivo è spento o non raggiungibile, un firewall blocca la porta, "
               "oppure il servizio è bloccato o troppo lento (puoi alzare il timeout nelle opzioni avanzate).",
    "unreachable": "La rete non arriva a quell'indirizzo: il dispositivo è su un'altra rete, Tailscale o la VPN sono spenti, "
                   "o l'indirizzo è sbagliato.",
    "tls": "Il certificato HTTPS non va bene (scaduto, autofirmato o fatto per un altro nome). Se è un tuo servizio con "
           "certificato autofirmato, spegni «Verifica il certificato HTTPS» nelle opzioni avanzate.",
    "http5": "Il servizio risponde ma con un errore interno (5xx): guarda i log del servizio o del container. 502 o 504 "
             "di solito vogliono dire che il proxy (Tailscale Serve, nginx...) non raggiunge il servizio che c'è dietro.",
    "http404": "Quell'indirizzo non esiste (404): controlla il percorso dopo il nome, per esempio /health oppure /api/health.",
    "http401": "Serve l'autorizzazione (401 o 403): aggiungi l'intestazione con il token nelle opzioni avanzate, "
               "oppure usa un endpoint pubblico.",
    "http4": "Il servizio rifiuta la richiesta (4xx): controlla indirizzo, metodo e intestazioni.",
    "http3": "Il servizio rimanda a un altro indirizzo e quel codice non è tra quelli accettati: aggiungilo ai codici "
             "accettati oppure usa direttamente l'indirizzo finale.",
    "keyword": "La pagina risponde ma non contiene la parola cercata: forse è cambiata, oppure arriva una pagina di "
               "login o di errore. Guarda la risposta qui sotto.",
    "notjson": "L'health endpoint non risponde in JSON: probabilmente l'indirizzo porta a una pagina HTML "
               "(login, errore del proxy). Guarda la risposta qui sotto.",
    "jsonfield": "Nel JSON non c'è il campo indicato: controlla il percorso (es. status oppure checks.database.status) "
                 "confrontandolo con la risposta qui sotto.",
    "jsonvalue": "Il servizio dice di non stare bene: il campo dell'health endpoint ha un valore diverso da quello atteso. "
                 "La risposta completa dice quale parte non funziona.",
    "reset": "La connessione si è chiusa a metà: il servizio si è riavviato o è andato in crash mentre rispondeva.",
}


# Errori di rete raccontati con parole nostre: nelle risposte e negli avvisi va uno di questi testi, mai il messaggio
# grezzo dell'eccezione (può contenere dettagli interni). Il messaggio grezzo resta nel log della dashboard.
ERROR_TEXT = {
    "dns": "Nome non trovato (DNS)",
    "refused": "Connessione rifiutata: nessun servizio in ascolto",
    "unreachable": "Rete o dispositivo non raggiungibile",
    "tls": "Errore del certificato HTTPS o di TLS",
    "reset": "Connessione chiusa dall'altra parte",
    "timeout": "Nessuna risposta (timeout)",
    "other": "Errore di rete imprevisto: i dettagli sono nel log della dashboard (docker logs pi-dashboard)",
}
# codici di verifica di OpenSSL (X509_V_ERR_*) più comuni
CERT_TEXT = {9: "Certificato non ancora valido", 10: "Certificato scaduto", 18: "Certificato autofirmato",
             19: "Certificato autofirmato nella catena", 20: "Certificato di un'autorità sconosciuta",
             21: "Certificato di un'autorità sconosciuta", 62: "Certificato fatto per un altro nome",
             64: "Certificato fatto per un altro indirizzo IP"}
TLS_TEXT = [(r"certificate has expired", "Certificato scaduto"), (r"self[- ]signed", "Certificato autofirmato"),
            (r"hostname mismatch|doesn't match|IP address mismatch", "Certificato fatto per un altro nome"),
            (r"unable to get local issuer|unknown ca", "Certificato di un'autorità sconosciuta"),
            (r"WRONG_VERSION_NUMBER|UNSUPPORTED_PROTOCOL|PROTOCOL_VERSION|no protocols available",
             "Il servizio non usa HTTPS su questa porta, o usa una versione di TLS troppo vecchia")]


def describe_error(e: BaseException) -> tuple[str, str]:
    """(testo da mostrare, tipo di errore) per un errore di rete. Il testo è sempre uno di quelli scritti qui sopra."""
    if isinstance(e, ssl.SSLCertVerificationError):
        return CERT_TEXT.get(e.verify_code, ERROR_TEXT["tls"]), "tls"
    raw = f"{e.__class__.__name__} {e} {e.__cause__ or ''} {e.__context__ or ''}"
    key = next((k for pattern, k in HINTS if k in ERROR_TEXT and re.search(pattern, raw, re.IGNORECASE)), "other")
    if isinstance(e, (TimeoutError, httpx.TimeoutException)):
        key = "timeout"
    elif isinstance(e, socket.gaierror):
        key = "dns"
    elif isinstance(e, ConnectionRefusedError):
        key = "refused"
    if key == "tls":
        return next((t for pattern, t in TLS_TEXT if re.search(pattern, raw, re.IGNORECASE)), ERROR_TEXT["tls"]), key
    return ERROR_TEXT[key], key


_last_raw: dict[str, str] = {}


def _log_raw(target: str, key: str, e: BaseException) -> None:
    """Il messaggio completo va nel log: per gli errori imprevisti una volta ogni volta che cambia, gli altri solo in debug."""
    raw = f"{e.__class__.__name__}: {e}" + (f" (causa: {e.__cause__ or e.__context__})" if e.__cause__ or e.__context__ else "")
    if key == "other" and _last_raw.get(target) != raw:
        _last_raw[target] = raw
        log.warning("controllo %s non riuscito: %s", target, raw)
    else:
        log.debug("controllo %s non riuscito: %s", target, raw)


_LABEL_KEY = {**{t: k for k, t in ERROR_TEXT.items()}, **{t: "tls" for t in CERT_TEXT.values()}, **{t: "tls" for _, t in TLS_TEXT}}


def hint_for(err: str | None) -> str | None:
    """Una spiegazione semplice dell'errore e cosa controllare."""
    if not err:
        return None
    if err in _LABEL_KEY:                       # uno dei nostri testi: il tipo di errore è già noto
        return HINT_TEXT.get(_LABEL_KEY[err])
    for pattern, key in HINTS:
        if re.search(pattern, err, re.IGNORECASE):
            return HINT_TEXT[key]
    return None


def _local_ips() -> set[str]:
    from . import system
    ips = {"127.0.0.1", "::1"}
    try:
        for i in system.network_interfaces():
            ips.update(i["ipv4"])
            ips.update(i["ipv6"])
    except Exception:
        pass
    return ips


def _port_owner_hint(port: int) -> str | None:
    """Per un servizio sul Raspberry: chi usava quella porta (dalla sezione Porte)."""
    try:
        from . import ports
        e = next((x for x in ports.overview()["ports"] if x["proto"] == "tcp" and x["port"] == port), None)
    except Exception:
        return None
    if not e:
        return f"Sul Raspberry nessun programma ascolta sulla porta {port} e nessun container la usa."
    stopped = [o["name"] for o in e["owners"] if o.get("kind") == "container" and not o.get("running")]
    if stopped:
        return f"La porta {port} è del container «{stopped[0]}», che adesso è fermo: avvialo dalla pagina Container."
    return None


def _step(name: str, ok: bool, text: str, ms: float | None = None, hint: str | None = None, data: dict | None = None) -> dict:
    return {"name": name, "ok": ok, "text": text, "ms": ms, "hint": hint, "data": data or {}}


def diagnose(c: dict) -> dict:
    """Controllo passo per passo: nome (DNS), connessione, certificato, risposta. Si ferma al primo passo che non va."""
    kind, target, opts = c["kind"], c["target"], c.get("opts") or {}
    timeout = min(float(opts.get("timeout", 10) or 10), 15)
    steps: list[dict] = []
    if kind == "http":
        u = urlparse(target)
        host, port, tls = u.hostname or "", u.port or (443 if u.scheme == "https" else 80), u.scheme == "https"
    else:
        host, _, p = target.rpartition(":")
        host, port, tls = host.strip("[]"), int(p), False

    def done() -> dict:
        bad = next((s for s in steps if not s["ok"]), None)
        summary = (bad["hint"] or bad["text"]) if bad else \
            "Adesso funziona tutto: il problema potrebbe essere stato temporaneo (riavvio, rete, carico)."
        return {"ts": int(time.time()), "ok": bad is None, "summary": summary, "steps": steps, "target": target}

    # 1. nome -> indirizzi
    t0 = time.perf_counter()
    try:
        ips = list(dict.fromkeys(i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)))
        literal = host in ips
        steps.append(_step("Indirizzo", True, "È già un indirizzo IP" if literal else f"{host} → {', '.join(ips[:4])}",
                           round((time.perf_counter() - t0) * 1000, 1)))
    except (socket.gaierror, UnicodeError) as e:
        log.info("diagnosi di %s: il nome non si risolve: %s", target, e)
        steps.append(_step("Indirizzo", False, f"{host} non si risolve: nome non trovato (DNS)", hint=HINT_TEXT["dns"]))
        return done()
    # 2. connessione alla porta
    ok_ip, errors = None, []
    for ip in ips[:3]:
        t0 = time.perf_counter()
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                ok_ip = ip
            steps.append(_step("Connessione", True, f"Porta {port} aperta su {ip}", round((time.perf_counter() - t0) * 1000, 1)))
            break
        except OSError as e:
            errors.append((ip, e))
    if ok_ip is None:
        ip, e = errors[0]
        log.info("diagnosi di %s: connessione a %s non riuscita: %s", target, ip, e)
        text, key = describe_error(e)
        msg = text[0].lower() + text[1:]
        hint = HINT_TEXT.get(key)
        if ip in _local_ips() or ip.startswith("127."):
            hint = " ".join(x for x in (hint, _port_owner_hint(port)) if x)
        steps.append(_step("Connessione", False, f"Porta {port} su {ip}: {msg}", hint=hint))
        return done()
    # 3. certificato
    if tls:
        t0 = time.perf_counter()
        verify = opts.get("verify_tls", True)
        try:
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2          # niente TLS 1.0 e 1.1
            if not verify:
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            with socket.create_connection((ok_ip, port), timeout=timeout) as raw:
                with ctx.wrap_socket(raw, server_hostname=host) as s_:
                    cert = s_.getpeercert() or {}
                    version = s_.version()
            data = {"version": version}
            if cert:
                subj = dict(x[0] for x in cert.get("subject", ()))
                issuer = dict(x[0] for x in cert.get("issuer", ()))
                days = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
                data.update(subject=subj.get("commonName"), issuer=issuer.get("organizationName") or issuer.get("commonName"),
                            days=days, names=[v for k, v in cert.get("subjectAltName", ()) if k == "DNS"][:6])
                text = f"Valido per {data['subject']}, emesso da {data['issuer']}, scade tra {days} giorni ({version})"
            else:
                text = f"Connessione cifrata ({version}), certificato non verificato come chiesto nelle opzioni"
            steps.append(_step("Certificato", True, text, round((time.perf_counter() - t0) * 1000, 1), data=data))
        except (ssl.SSLError, OSError, ValueError, KeyError) as e:
            log.info("diagnosi di %s: certificato non valido: %s", target, e)
            reason, key = describe_error(e) if isinstance(e, OSError) else (ERROR_TEXT["tls"], "tls")
            steps.append(_step("Certificato", False, reason, hint=HINT_TEXT.get(key) or HINT_TEXT["tls"]))
            return done()
    # 4. risposta (come la vede il controllo vero)
    if kind == "http":
        res = run_check("http", target, timeout=timeout, opts=opts)
        d = res.detail or {}
        info = f"HTTP {d['status']} in {res.ms} ms" if d.get("status") else (res.err or "")
        if d.get("redirects"):
            info += f", dopo {d['redirects']} reindirizzamenti verso {d['url']}"
        steps.append(_step("Risposta", res.ok, info if res.ok else f"{res.err} ({info})" if d.get("status") else res.err or "errore",
                           res.ms, None if res.ok else hint_for(res.err), d))
    return done()


def paused(c: dict, now: float) -> bool:
    """In manutenzione: niente controlli e niente avvisi fino a paused_until."""
    return bool(c.get("paused_until")) and c["paused_until"] > now


def fmt_duration(sec: int) -> str:
    if sec < 120:
        return f"{sec} s"
    if sec < 5400:
        return f"{round(sec / 60)} min"
    if sec < 172800:
        return f"{sec / 3600:.1f} ore".replace(".0", "")
    return f"{round(sec / 86400)} giorni"


class Monitor:
    def __init__(self, runner: Callable = run_check, notify: Callable = alerts.notify):
        self.runner, self.notify = runner, notify
        self.last_run: dict[int, float] = {}
        self.last_cert: dict[int, float] = {}
        self.state: dict[int, dict] = {}       # id -> {ok, ms, err, ts, fails, down, cert_days}
        self.pool = ThreadPoolExecutor(max_workers=8)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=8)

    def _loop(self) -> None:
        while not self._stop.wait(2):
            try:
                self.tick()
            except Exception:
                pass

    def _execute(self, c: dict, now: float):
        want_cert = now - self.last_cert.get(c["id"], 0) >= CERT_RECHECK
        if want_cert:
            self.last_cert[c["id"]] = now
        return self.runner(c["kind"], c["target"], opts=c.get("opts") or {}, check_cert=want_cert)

    def tick(self, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        due = [c for c in db.list_checks() if c["enabled"] and not paused(c, now)
               and now - self.last_run.get(c["id"], 0) >= c["interval"]]
        for c in due:
            self.last_run[c["id"]] = now
        if not due:
            return
        results = list(self.pool.map(lambda c: self._execute(c, now), due))
        for c, res in zip(due, results):
            self._record(c, res, int(now))

    def run_now(self, check_id: int) -> None:
        """Esegue subito un controllo (dopo averlo creato o modificato)."""
        for c in db.list_checks():
            if c["id"] == check_id:
                now = time.time()
                self.last_run[check_id] = now
                self.last_cert.pop(check_id, None)
                self._record(c, self._execute(c, now), int(now))

    def run_all(self) -> int:
        """«Controlla tutti ora»: i controlli attivi e non in manutenzione, in parallelo."""
        now = time.time()
        due = [c for c in db.list_checks() if c["enabled"] and not paused(c, now)]
        for c in due:
            self.last_run[c["id"]] = now
            self.last_cert.pop(c["id"], None)
        for c, res in zip(due, self.pool.map(lambda c: self._execute(c, now), due)):
            self._record(c, res, int(now))
        return len(due)

    def forget(self, check_id: int) -> None:
        for d in (self.state, self.last_run, self.last_cert):
            d.pop(check_id, None)

    def _alerts_on(self) -> bool:
        return alerts.load_settings().get("monitor_alerts", True)

    def _emit(self, c: dict, level: str, msg: str, ts: int) -> None:
        """Avvisi spenti in Sistema: niente. Avvisi spenti solo per questo controllo: resta l'evento, senza Telegram né webhook."""
        if not self._alerts_on() or paused(c, ts):      # in manutenzione anche «Controlla ora» resta in silenzio
            return
        if (c.get("opts") or {}).get("notify", True):
            acts = None
            if level == "warn":                     # pulsanti sotto l'avviso su Telegram
                acts = [("🔄 Controlla ora", "chk_run", str(c["id"])), ("🔎 Diagnosi", "chk_diag", str(c["id"])),
                        ("⏸ Manutenzione 1 ora", "chk_pause", str(c["id"]))]
            self.notify(level, "monitor", msg, ts, actions=acts)
        else:
            db.add_event(level, "monitor", msg, ts)

    def _record(self, c: dict, res, ts: int) -> None:
        ok, ms, err = res[0], res[1], res[2]
        cert = res[3] if len(res) > 3 else None
        cid, opts = c["id"], c.get("opts") or {}
        retries = int(opts.get("retries", 2))
        slow_ms = int(opts.get("slow_ms", 0) or 0)
        db.insert_check_result(cid, ts, ok, ms, err)
        st = self.state.get(cid)
        if st is None:
            st = {"fails": 0, "down": db.open_incident_id(cid) is not None, "first_fail": None, "cert_warned": False,
                  "slow": False, "slow_n": 0}
        st.update(ok=ok, ms=ms, err=err, ts=ts, detail=(res[4] if len(res) > 4 else None) if not ok else None)
        if cert is not None:
            st["cert_days"] = cert
        if paused(c, ts):
            # manutenzione («Controlla ora» a mano): si mostra il risultato, ma un fermo previsto non apre interruzioni
            self.state[cid] = st
            return
        if ok:
            if st["down"]:
                dur = db.close_incident(cid, ts)
                tail = f" dopo {fmt_duration(dur)}" if dur else ""
                self._emit(c, "info", f"«{c['name']}» è di nuovo raggiungibile{tail}", ts)
            st.update(fails=0, down=False, first_fail=None)
            # lento: tante risposte di fila sopra la soglia quanti gli errori che fanno scattare l'avviso
            if slow_ms and ms is not None and ms > slow_ms:
                st["slow_n"] += 1
                if st["slow_n"] >= retries and not st["slow"]:
                    st["slow"] = True
                    self._emit(c, "warn", f"«{c['name']}» risponde lentamente: {round(ms)} ms (soglia {slow_ms} ms)", ts)
            else:
                st["slow_n"] = 0
                if st["slow"]:
                    st["slow"] = False
                    if slow_ms:
                        self._emit(c, "info", f"«{c['name']}» risponde di nuovo in tempo ({round(ms or 0)} ms)", ts)
        else:
            st.update(slow=False, slow_n=0)            # se non risponde, l'avviso giusto è quello di irraggiungibilità
            st["fails"] += 1
            st["first_fail"] = st["first_fail"] or ts
            if st["fails"] >= retries and not st["down"]:
                st["down"] = True
                db.open_incident(cid, st["first_fail"], err)
                self._emit(c, "warn", f"«{c['name']}» non è raggiungibile ({err or 'errore'})", ts)
            # dopo un errore si ricontrolla presto, per confermarlo (o smentirlo) senza aspettare l'intervallo intero
            if not st["down"]:
                self.last_run[cid] = ts - c["interval"] + min(c["interval"], RETRY_DELAY)
        warn_days = int(opts.get("ssl_warn_days", 0) or 0)
        days = st.get("cert_days")
        if warn_days and days is not None:
            if days <= warn_days and not st["cert_warned"]:
                st["cert_warned"] = True
                what = "è scaduto" if days < 0 else f"scade tra {days} giorni"
                self._emit(c, "warn", f"Il certificato di «{c['name']}» {what}", ts)
            elif days > warn_days:
                st["cert_warned"] = False
        self.state[cid] = st


monitor = Monitor()

"""Configurazione letta da variabili d'ambiente (vedi .env.example)."""
import os
import secrets
from pathlib import Path


def _int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


DATA_DIR = Path(os.environ.get("DATA_DIR", "./data")).resolve()
DB_PATH = DATA_DIR / "metrics.db"

# Radice del filesystem dell'host montata nel container (sola lettura).
# Se la cartella non esiste si usa il filesystem locale.
HOST_ROOT = os.environ.get("HOST_ROOT", "/host")

PORT = _int("PORT", 8080)
# Dove ascolta: "all" (tutte le interfacce: rete locale e Tailscale), "tailscale" (solo l'IP dell'interfaccia
# Tailscale), oppure un IP (es. 127.0.0.1). Chi può davvero entrare lo decide ALLOWED_NETWORKS.
BIND_ADDRESS = os.environ.get("BIND_ADDRESS", "all")
TAILSCALE_INTERFACE = os.environ.get("TAILSCALE_INTERFACE", "tailscale0")
BIND_WAIT_SECONDS = _int("BIND_WAIT_SECONDS", 120)
# Reti da cui sono accettate le richieste: nomi (tailscale, lan, loopback) e/o indirizzi CIDR, separati da virgola.
# "any" disattiva il filtro. Predefinito: Tailscale, rete locale e il Pi stesso, mai Internet.
ALLOWED_NETWORKS = os.environ.get("ALLOWED_NETWORKS", "tailscale,lan,loopback")
PASSWORD = os.environ.get("DASH_PASSWORD", "")
# Valori copiati da un esempio: non vanno mai accettati come password vera
PLACEHOLDER_PASSWORDS = {"cambiami", "changeme", "change-me", "password", "your-password", "la-tua-password"}
SESSION_HOURS = _int("SESSION_HOURS", 24 * 7)
COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"

LIVE_INTERVAL = _float("LIVE_INTERVAL", 2.0)      # secondi: aggiornamento dati live
SAMPLE_INTERVAL = _float("SAMPLE_INTERVAL", 10.0)  # secondi: scrittura nel DB
RAW_RETENTION_HOURS = _int("RAW_RETENTION_HOURS", 6)
RETENTION_DAYS = _int("RETENTION_DAYS", 30)

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT = os.environ.get("TELEGRAM_CHAT_ID", "")

# Webhook generico per gli avvisi (ntfy, Discord, Slack, Home Assistant...). Formato "json" o "text".
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
WEBHOOK_FORMAT = os.environ.get("WEBHOOK_FORMAT", "json").lower()

# Pagina di stato di sola lettura (/status), senza login, con i controlli del Monitor marcati come pubblici.
STATUS_PAGE = os.environ.get("STATUS_PAGE", "false").lower() == "true"
STATUS_TITLE = os.environ.get("STATUS_TITLE", "Stato dei servizi")

# Nome dell'immagine di questo stesso container: serve per eseguire
# riavvio/spegnimento dell'host tramite un container "helper" temporaneo.
SELF_IMAGE = os.environ.get("SELF_IMAGE", "pi-dashboard:latest")

DOCKER_ENABLED = os.environ.get("DOCKER_ENABLED", "true").lower() == "true"
POWER_ENABLED = os.environ.get("POWER_ENABLED", "true").lower() == "true"

# Sezione Porte: socket di tailscaled per leggere Tailscale Serve e Funnel del Pi (LocalAPI, sola lettura).
# Vuoto = lo cerca da solo in /run/tailscale/tailscaled.sock dell'host, visibile attraverso la cartella /host.
TAILSCALE_SOCKET = os.environ.get("TAILSCALE_SOCKET", "")
# Legge Serve e Funnel anche dai container Tailscale "sidecar" (immagine tailscale/tailscale) eseguendo
# `tailscale serve status --json` al loro interno: un comando di sola lettura.
TAILSCALE_SIDECARS = os.environ.get("TAILSCALE_SIDECARS", "true").lower() == "true"

# Aggiornamenti: controlla ogni N ore immagini, repository git dei progetti e pacchetti apt (sola lettura).
# PROJECT_UPDATES=false toglie il pulsante che aggiorna un progetto (git pull, pull delle immagini, build e riavvio).
UPDATES_SCAN_HOURS = _int("UPDATES_SCAN_HOURS", 6)
PROJECT_UPDATES = os.environ.get("PROJECT_UPDATES", "true").lower() == "true"

# Backup settimanali del database (compressi). Predefinito: data/backups. Per tenerli su un altro disco
# monta quel disco nel container e indica qui il percorso.
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", "") or DATA_DIR / "backups").resolve()

# Verifica in due passaggi: alla prima entrata da un dispositivo arriva un codice su Telegram (solo con il bot
# configurato). TWOFA=false la spegne del tutto (per esempio se il bot non funziona e devi entrare lo stesso).
TWOFA = os.environ.get("TWOFA", "true").lower() == "true"
TWOFA_REMEMBER_DAYS = max(1, _int("TWOFA_REMEMBER_DAYS", 90))       # per quanti giorni un dispositivo resta ricordato

# Bot Telegram interattivo (comandi e pulsanti sotto gli avvisi). Risponde solo a TELEGRAM_CHAT_ID; se quella chat è
# un gruppo, solo agli utenti (id numerici) in TELEGRAM_ADMINS, separati da virgola.
TELEGRAM_COMMANDS = os.environ.get("TELEGRAM_COMMANDS", "true").lower() == "true"
TELEGRAM_ADMINS = os.environ.get("TELEGRAM_ADMINS", "")


def _write_private(path: Path, text: str) -> None:
    """Crea il file già con permessi 0600 (nessun istante in cui è leggibile da altri)."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)


def ensure_runtime() -> str:
    """Crea la cartella dati, risolve password e chiave di sessione."""
    # tutto quello che la dashboard crea (database, backup, copie temporanee) è leggibile solo da root:
    # il database contiene anche i token delle intestazioni dei controlli del Monitor
    os.umask(0o077)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for p in [DATA_DIR, BACKUP_DIR, *DATA_DIR.glob("metrics.db*"), *(BACKUP_DIR.glob("*.gz") if BACKUP_DIR.is_dir() else [])]:
        try:
            p.chmod(0o700 if p.is_dir() else 0o600)
        except OSError:
            pass
    global PASSWORD
    if PASSWORD.strip().lower() in PLACEHOLDER_PASSWORDS:
        print("[pi-dashboard] DASH_PASSWORD è ancora il valore d'esempio: non lo accetto. "
              "Imposta una password tua nel file .env.", flush=True)
        PASSWORD = ""
    if not PASSWORD:
        # La password generata non si scrive mai nei log: va in un file leggibile solo da root, e resta la stessa
        # a ogni avvio finché non imposti DASH_PASSWORD.
        pw_file = DATA_DIR / ".password"
        if not pw_file.exists():
            _write_private(pw_file, secrets.token_urlsafe(12))
        PASSWORD = pw_file.read_text().strip()
        print(f"[pi-dashboard] DASH_PASSWORD non impostata: uso la password generata e salvata in {pw_file}. "
              "Leggila con: docker compose exec pi-dashboard cat /data/.password", flush=True)
    if len(PASSWORD) < 12:
        print("[pi-dashboard] Attenzione: la password è corta. Usane una di almeno 12 caratteri (DASH_PASSWORD nel .env).",
              flush=True)
    key_file = DATA_DIR / ".secret"
    if not key_file.exists():
        _write_private(key_file, secrets.token_hex(32))
    return key_file.read_text().strip()

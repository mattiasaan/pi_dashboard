"""Riepilogo periodico su Telegram (e webhook): sistema, Monitor, episodi, avvisi, container, aggiornamenti, backup."""
import time
from datetime import datetime

from . import alerts, backup, config, db, docker_api, system, updates

LAST_KEY = "summary_last"
MONTHS = ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"]


def _n(v, d: int = 0) -> str:
    return "-" if v is None else f"{v:.{d}f}".replace(".", ",")


def _dur(sec: float) -> str:
    m = max(1, round(sec / 60))
    return f"{m} min" if m < 90 else f"{m // 60} h {m % 60} min" if m < 2880 else f"{round(m / 1440)} giorni"


def _day(ts: float) -> str:
    d = datetime.fromtimestamp(ts, system.local_tz())
    return f"{d.day} {MONTHS[d.month - 1]}"


def build(period: int, now: float | None = None) -> str:
    now = int(now or time.time())
    since = now - period
    tz = system.local_tz()
    st = db.period_stats(since, now)
    m = st["metrics"]
    title = "riepilogo di oggi" if period <= 86400 else f"riepilogo della settimana ({_day(since)} - {_day(now)})"
    lines = [f"📊 Raspberry: {title}"]

    if m.get("n"):
        lines.append(f"🖥 Sistema: CPU media {_n(m['cpu'])}% (picco {_n(m['cpu_max'])}%), memoria media {_n(m['mem'])}%, "
                     f"temperatura max {_n(m['temp_max'], 1)} °C, disco {_n(system.root_disk_percent())}%")
    else:
        lines.append("🖥 Sistema: nessun dato nel periodo")

    checks = [c for c in db.list_checks() if c["enabled"]]
    if checks:
        down = {}
        for i in st["incidents"]:
            down.setdefault(i["check_id"], []).append(min(i["end"] or now, now) - max(i["start"], since))
        rows = []
        for c in checks:
            up = db.check_uptime(c["id"], since)
            if up is not None and (up < 100 or c["id"] in down):
                inc = down.get(c["id"], [])
                extra = f", {len(inc)} {'interruzione' if len(inc) == 1 else 'interruzioni'}, giù {_dur(sum(inc))}" if inc else ""
                rows.append((up, f"{c['name']} {_n(up, 1)}%{extra}"))
        if rows:
            rows.sort()
            lines.append(f"🌐 Monitor: {len(checks)} controlli; da guardare: " + "; ".join(r for _, r in rows[:6]))
        else:
            lines.append(f"🌐 Monitor: {len(checks)} controlli, sempre raggiungibili")

    eps = [e for e in db.episodes(since, now) if e["start"] >= since or (e["end"] or now) >= since]
    if eps:
        parts = [f"{'CPU' if e['kind'] == 'cpu' else 'memoria'} {_dur((e['end'] or now) - e['start'])}"
                 + (f" ({e['procs'][0]['name']})" if e["procs"] else "") for e in eps[:4]]
        lines.append(f"🔥 Episodi di carico: {len(eps)}: " + ", ".join(parts))

    ev = st["events"]
    if ev.get("crit") or ev.get("warn"):
        lines.append(f"⚠️ Eventi: {ev.get('crit', 0)} critici, {ev.get('warn', 0)} avvisi")

    if config.DOCKER_ENABLED:
        try:
            ctrs = docker_api.list_containers(with_stats=False)
            stopped = [c["name"] for c in ctrs if c["status"] != "running"]
            lines.append(f"📦 Container: {len(ctrs) - len(stopped)} in esecuzione"
                         + (f"; fermi: {', '.join(stopped[:8])}" if stopped else ""))
        except docker_api.DockerUnavailable:
            lines.append("📦 Container: Docker non raggiungibile")

    us = updates.state()
    news = sorted(n for n, p in (us.get("projects") or {}).items() if p.get("available") and n)
    apt = (us.get("apt") or {}).get("count") or 0
    if news or apt:
        lines.append("⬆️ Aggiornamenti: " + "; ".join(x for x in (", ".join(news), f"{apt} pacchetti di sistema" if apt else "") if x))

    b = backup.last()
    if b and b.get("ts", 0) >= since:
        when = datetime.fromtimestamp(b["ts"], tz).strftime("%d/%m alle %H:%M")
        lines.append(f"💾 Backup: ✅ fatto il {when} ({_n(b['size'] / 1024 ** 2, 1)} MB), {b['kept']} conservati" if b["ok"]
                     else f"💾 Backup: ❌ non riuscito il {when}: {b.get('error', 'errore')}")
    elif alerts.load_settings().get("backup") and period > 86400:
        lines.append("💾 Backup: ❌ nessun backup questa settimana")
    return "\n".join(lines)[:4000]


def send(kind: str = "weekly", now: float | None = None) -> dict:
    """Prepara e invia il riepilogo; ritorna testo e canali usati. kind: daily, weekly o manual (prova da Sistema)."""
    s = alerts.load_settings()
    period = 86400 if kind == "daily" or (kind == "manual" and s.get("summary") == "daily") else 7 * 86400
    text = build(period, now)
    sent = []
    if alerts.telegram_enabled() and s.get("telegram"):
        alerts.send_telegram(text)
        sent.append("Telegram")
    if alerts.webhook_enabled() and s.get("webhook"):
        alerts.send_webhook("info", "summary", text, int(now or time.time()))
        sent.append("webhook")
    res = {"ts": int(now or time.time()), "kind": kind, "text": text, "sent": sent}
    db.set_setting(LAST_KEY, res)
    label = {"daily": "giornaliero", "weekly": "settimanale", "manual": "di prova"}.get(kind, "")
    db.add_event("info", "system", f"Riepilogo {label} inviato su {' e '.join(sent)}" if sent
                  else f"Riepilogo {label} pronto ma non inviato: Telegram e webhook non configurati")
    return res

"""Motore di allarmi con soglie, durata minima e isteresi (avvisa all'insorgere e al rientro)."""
import threading
import time
from datetime import datetime
from typing import Callable

import httpx

from . import config, db, system

DEFAULTS = {
    "temp_warn": 75, "temp_crit": 82,
    "cpu_high": 90, "cpu_secs": 120,
    "mem_high": 90, "disk_high": 90,
    "power_alerts": True, "container_alerts": True, "monitor_alerts": True,
    "telegram": True, "webhook": True,
    # episodi di carico nello Storico: CPU o memoria oltre la soglia per almeno N minuti, con i processi responsabili
    "episodes": True, "ep_cpu": 85, "ep_mem": 85, "ep_minutes": 10,
    # riepilogo su Telegram (e webhook): off, daily o weekly; giorno 0 = lunedì; ora del Raspberry
    "summary": "weekly", "summary_day": 0, "summary_time": "09:00",
    # ore silenziose: passano solo gli avvisi critici, gli altri arrivano tutti insieme alla fine
    "quiet": False, "quiet_start": "23:00", "quiet_end": "07:30",
    # backup settimanale del database, 5 minuti prima del riepilogo (stesso giorno e ora), tenuto per un anno
    "backup": True,
    # verifica in due passaggi via Telegram per i dispositivi nuovi (solo con il bot configurato e TWOFA=true)
    "twofa": True,
    # bot Telegram: comandi e pulsanti (solo con il bot configurato e TELEGRAM_COMMANDS=true)
    "tg_commands": True,
    # sicurezza della rete di casa: avvisi per accessi SSH, porte nuove, dispositivi nuovi
    "sec_ssh": True, "sec_ports": True, "sec_devices": True,
}
LIMITS = {
    "temp_warn": (40, 100), "temp_crit": (40, 110), "cpu_high": (10, 100), "cpu_secs": (10, 3600),
    "mem_high": (10, 100), "disk_high": (10, 100),
    "ep_cpu": (10, 100), "ep_mem": (10, 100), "ep_minutes": (1, 240), "summary_day": (0, 6),
}
CHOICES = {"summary": ("off", "daily", "weekly")}
TIMES = ("summary_time", "quiet_start", "quiet_end")


def load_settings() -> dict:
    saved = db.get_setting("alerts", {}) or {}
    return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}


def parse_hhmm(v) -> tuple[int, int]:
    h, _, m = str(v).partition(":")
    if not (h.isdigit() and m.isdigit() and 0 <= int(h) <= 23 and 0 <= int(m) <= 59 and len(m) == 2):
        raise ValueError("Orario non valido: usa il formato 09:30")
    return int(h), int(m)


def validate_settings(data: dict) -> dict:
    out = {}
    for k, v in data.items():
        if k not in DEFAULTS:
            continue
        if isinstance(DEFAULTS[k], bool):
            out[k] = bool(v)
        elif k in CHOICES:
            if v not in CHOICES[k]:
                raise ValueError(f"{k} non valido")
            out[k] = v
        elif k in TIMES:
            h, m = parse_hhmm(v)
            out[k] = f"{h:02d}:{m:02d}"
        else:
            lo, hi = LIMITS[k]
            n = float(v)
            if not lo <= n <= hi:
                raise ValueError(f"{k} deve essere tra {lo} e {hi}")
            out[k] = int(n) if n == int(n) else n
    return out


def telegram_enabled() -> bool:
    return bool(config.TELEGRAM_TOKEN and config.TELEGRAM_CHAT)


def send_telegram_sync(text: str) -> None:
    """Invio che aspetta la risposta di Telegram (per i codici di accesso): solleva RuntimeError se non parte."""
    try:
        r = httpx.post(f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/sendMessage",
                       json={"chat_id": config.TELEGRAM_CHAT, "text": text}, timeout=10)
    except httpx.HTTPError as e:
        raise RuntimeError(f"Telegram non raggiungibile ({e.__class__.__name__})") from None
    if r.status_code != 200:
        raise RuntimeError(f"Telegram ha risposto {r.status_code}")


def send_telegram(text: str, actions: list | None = None) -> None:
    """Invio in un thread a parte. actions: pulsanti sotto il messaggio [(etichetta, azione, argomento)]."""
    def _go():
        payload = {"chat_id": config.TELEGRAM_CHAT, "text": text}
        if actions:
            from .tgbot import bot
            markup = bot.markup(actions)
            if markup:
                payload["reply_markup"] = markup
        try:
            httpx.post(f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/sendMessage", json=payload, timeout=8)
        except httpx.HTTPError:
            pass
    threading.Thread(target=_go, daemon=True).start()


def webhook_enabled() -> bool:
    return bool(config.WEBHOOK_URL)


def send_webhook(level: str, kind: str, message: str, ts: int) -> None:
    def _go():
        try:
            if config.WEBHOOK_FORMAT == "text":      # ntfy e simili: corpo semplice
                prio = {"crit": "urgent", "warn": "high"}.get(level, "default")
                httpx.post(config.WEBHOOK_URL, content=message.encode("utf-8"), timeout=8,
                           headers={"Title": "Raspberry", "Priority": prio})
            else:
                httpx.post(config.WEBHOOK_URL, timeout=8, json={
                    "level": level, "kind": kind, "message": message, "ts": ts,
                    "text": f"Raspberry: {message}", "content": f"Raspberry: {message}"})
        except httpx.HTTPError:
            pass
    threading.Thread(target=_go, daemon=True).start()


def quiet_now(s: dict | None = None, now: float | None = None) -> bool:
    """Siamo nelle ore silenziose (ora del Raspberry)? Funziona anche a cavallo della mezzanotte."""
    s = s or load_settings()
    if not s.get("quiet"):
        return False
    try:
        a, b = parse_hhmm(s["quiet_start"]), parse_hhmm(s["quiet_end"])
    except ValueError:
        return False
    t = datetime.fromtimestamp(now or time.time(), system.local_tz())
    cur = (t.hour, t.minute)
    return a <= cur < b if a < b else (cur >= a or cur < b) if a != b else False


_held: list[tuple[int, str, str]] = []      # avvisi trattenuti nelle ore silenziose: (istante, gravità, testo)
_held_lock = threading.Lock()


def take_held() -> list[tuple[int, str, str]]:
    with _held_lock:
        out = list(_held)
        _held.clear()
    return out


def send_held_digest(items: list[tuple[int, str, str]]) -> None:
    """Fine delle ore silenziose: un messaggio solo con quello che è successo."""
    if not items:
        return
    tz = system.local_tz()
    lines = [f"{'🟠' if lvl == 'warn' else 'ℹ️'} {datetime.fromtimestamp(ts, tz):%H:%M} {msg}" for ts, lvl, msg in items[-20:]]
    more = f"\n… e altri {len(items) - 20}" if len(items) > 20 else ""
    text = f"🌙 Raspberry: durante le ore silenziose ({len(items)}):\n" + "\n".join(lines) + more
    s = load_settings()
    if telegram_enabled() and s.get("telegram"):
        send_telegram(text)
    if webhook_enabled() and s.get("webhook"):
        send_webhook("info", "alert", text, int(time.time()))


def notify(level: str, kind: str, message: str, ts: int | None = None, actions: list | None = None) -> None:
    db.add_event(level, kind, message, ts)
    s = load_settings()
    to_tg = level in ("warn", "crit") and telegram_enabled() and s.get("telegram")
    # il webhook riceve anche i rientri (info) di avvisi e monitor, così sai quando è tornato tutto a posto
    to_wh = webhook_enabled() and s.get("webhook") and (level in ("warn", "crit") or kind in ("monitor", "alert"))
    if (to_tg or to_wh) and level != "crit" and quiet_now(s):
        with _held_lock:                    # di notte passano solo i critici; il resto arriva alla fine, tutto insieme
            _held.append((ts or int(time.time()), level, message))
        return
    if to_tg:
        icon = "🔴" if level == "crit" else "🟠"
        if actions:
            send_telegram(f"{icon} Raspberry: {message}", actions)
        else:
            send_telegram(f"{icon} Raspberry: {message}")
    if to_wh:
        send_webhook(level, kind, message, ts or int(time.time()))


class AlertEngine:
    """Ogni regola scatta quando la condizione dura da `hold` secondi e rientra quando scompare."""

    def __init__(self, settings_fn: Callable[[], dict] = load_settings,
                 notify_fn: Callable[..., None] = notify):
        self.settings_fn = settings_fn
        self.notify_fn = notify_fn
        self.since: dict[str, float] = {}
        self.active: dict[str, dict] = {}

    def _rules(self, snap: dict, flags: dict, s: dict) -> list[tuple[str, str, str, bool, float]]:
        temp = snap.get("temp")
        rules = [
            ("temp_crit", "crit", f"Temperatura critica: {temp}°C", temp is not None and temp >= s["temp_crit"], 5),
            ("temp_warn", "warn", f"Temperatura alta: {temp}°C",
             temp is not None and temp >= s["temp_warn"] and temp < s["temp_crit"], 20),
            ("cpu", "warn", f"CPU oltre {s['cpu_high']}% da almeno {s['cpu_secs']} s (ora {snap.get('cpu')}%)",
             snap.get("cpu", 0) >= s["cpu_high"], s["cpu_secs"]),
            ("mem", "warn", f"Memoria oltre {s['mem_high']}% (ora {snap.get('mem')}%)",
             snap.get("mem", 0) >= s["mem_high"], 30),
            ("disk", "warn", f"Disco oltre {s['disk_high']}% (ora {snap.get('disk')}%)",
             snap.get("disk", 0) >= s["disk_high"], 60),
        ]
        if s.get("power_alerts"):
            rules.append(("undervolt", "crit", "Sotto-tensione: alimentatore o cavo insufficiente",
                          bool(flags.get("undervoltage")), 0))
            rules.append(("throttle", "warn", "Throttling della CPU attivo",
                          bool(flags.get("throttled")) or bool(flags.get("freq_capped")), 5))
        return rules

    def feed(self, snap: dict, flags: dict | None = None, now: float | None = None) -> None:
        now = now if now is not None else time.time()
        s = self.settings_fn()
        for key, level, msg, cond, hold in self._rules(snap, flags or {}, s):
            if cond:
                first = self.since.setdefault(key, now)
                if now - first >= hold and key not in self.active:
                    self.active[key] = {"level": level, "message": msg, "since": int(now)}
                    acts = [("Processi più attivi", "top", "")] if key in ("cpu", "mem", "temp_warn", "temp_crit") else None
                    self.notify_fn(level, "alert", msg, int(now), actions=acts)
            else:
                self.since.pop(key, None)
                if key in self.active:
                    old = self.active.pop(key)
                    self.notify_fn("info", "alert", f"Rientrato: {old['message'].split(':')[0].split(' oltre')[0]}", int(now))
        # temp_warn e temp_crit sono mutuamente esclusivi: se sale a crit, chiudi warn in silenzio
        if "temp_crit" in self.active:
            self.active.pop("temp_warn", None)

    def active_list(self) -> list[dict]:
        return [{"key": k, **v} for k, v in self.active.items()]

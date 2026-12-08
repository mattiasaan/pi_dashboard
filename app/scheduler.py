"""Lavori periodici in un thread a parte (non rallentano la raccolta delle metriche):

- CPU e memoria di ogni container, ogni minuto (più le medie orarie);
- backup settimanale del database e riepilogo su Telegram, all'ora del Raspberry (il backup 5 minuti prima);
- controllo degli aggiornamenti ogni UPDATES_SCAN_HOURS ore e registrazione degli aggiornamenti finiti;
- alla fine delle ore silenziose, un messaggio con gli avvisi trattenuti.
"""
import logging
import threading
import time
from datetime import datetime, timedelta

from . import alerts, backup, config, db, disks, docker_api, netsec, report, system, updates

log = logging.getLogger("scheduler")

STATE_KEY = "schedule"
BACKUP_BEFORE = 5               # minuti di anticipo del backup sul riepilogo
GRACE = {"backup": 3 * 86400, "summary": 12 * 3600}     # Pi spento all'ora giusta: si recupera entro questo tempo


def _local(now: float):
    return datetime.fromtimestamp(now, system.local_tz())


def last_target(s: dict, what: str, now: float) -> float | None:
    """L'ultimo istante (già passato) in cui doveva partire il backup o il riepilogo."""
    h, m = alerts.parse_hhmm(s["summary_time"])
    local = _local(now)
    if what == "summary" and s["summary"] == "off":
        return None
    if what == "summary" and s["summary"] == "daily":
        t = local.replace(hour=h, minute=m, second=0, microsecond=0)
        return (t if t <= local else t - timedelta(days=1)).timestamp()
    # settimanale: giorno e ora del riepilogo; il backup qualche minuto prima
    before = timedelta(minutes=BACKUP_BEFORE if what == "backup" else 0)
    t = local.replace(hour=h, minute=m, second=0, microsecond=0) - timedelta(days=(local.weekday() - int(s["summary_day"])) % 7)
    if t - before > local:
        t -= timedelta(days=7)
    return (t - before).timestamp()


def next_runs(s: dict, now: float | None = None) -> dict:
    now = now or time.time()
    out = {}
    for what, on in (("backup", s.get("backup")), ("summary", s.get("summary") != "off")):
        t = last_target(s, what, now) if on else None
        if t is not None:
            step = 86400 if what == "summary" and s["summary"] == "daily" else 7 * 86400
            out[what] = int(t + step)
        else:
            out[what] = None
    return out


class Scheduler:
    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = time.time()
        self._last_ctr = 0.0
        self._last_poll = 0.0
        self._ctr_hour: int | None = None
        self._last_sec = 0.0
        self._last_lan = 0.0

    def start(self) -> None:
        self._stop.clear()
        self._started = time.time()
        self._thread = threading.Thread(target=self._loop, name="scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def _loop(self) -> None:
        while not self._stop.wait(10):
            self.tick()

    def tick(self, now: float | None = None) -> None:
        now = now or time.time()
        for step in (self._containers, self._jobs, self._timed, self._scan, self._quiet_end, self._security, self._lan, self._daily):
            try:
                step(now)
            except Exception:
                log.exception("lavoro periodico non riuscito: %s", step.__name__)

    # -- storico dei container
    def _containers(self, now: float) -> None:
        if not config.DOCKER_ENABLED or now - self._last_ctr < 60:
            return
        self._last_ctr = now
        ts = int(now) // 60 * 60
        rows = [(c["name"], c["cpu"], c["mem_used"]) for c in docker_api.list_containers(with_stats=True)
                if c["status"] == "running" and (c["cpu"] is not None or c["mem_used"] is not None)]
        db.insert_ctr(ts, rows)
        hour = ts // 3600 * 3600
        if self._ctr_hour != hour:                  # ora nuova: medie dell'ora appena finita
            db.rollup_ctr_hour(hour - 3600)
            self._ctr_hour = hour
        db.rollup_ctr_hour(hour)                    # e quella in corso, così i grafici lunghi arrivano fino a ora

    # -- aggiornamenti finiti (anche mentre la dashboard si riavviava)
    def _jobs(self, now: float) -> None:
        if config.DOCKER_ENABLED and now - self._last_poll >= 10:
            self._last_poll = now
            done = updates.poll_jobs()
            if done:
                updates.scan_async()                # dopo un aggiornamento lo stato cambia: si ricontrolla
                from .tgbot import bot
                bot.jobs_done(done)

    def _scan(self, now: float) -> None:
        hours = config.UPDATES_SCAN_HOURS
        if not config.DOCKER_ENABLED or hours <= 0 or now - self._started < 120:
            return
        if now - (updates.state().get("ts") or 0) >= hours * 3600:
            updates.scan_async()

    # -- backup e riepilogo all'ora scelta
    def _timed(self, now: float) -> None:
        s = alerts.load_settings()
        st = db.get_setting(STATE_KEY, None)
        if st is None:                               # prima volta: si parte dalla prossima scadenza, niente invii a sorpresa
            db.set_setting(STATE_KEY, {"backup": now, "summary": now})
            return
        for what in ("backup", "summary"):           # prima il backup, così il riepilogo ne riporta l'esito
            if what == "backup" and not s.get("backup"):
                continue
            target = last_target(s, what, now)
            if target is None or st.get(what, 0) >= target or now - target > GRACE[what]:
                continue
            st[what] = now
            db.set_setting(STATE_KEY, st)
            if what == "backup":
                backup.run("settimanale")
            else:
                report.send(s["summary"], now)

    # -- sicurezza e dischi: ogni 5 minuti le cose leggere, ogni 15 la rete, una volta al giorno SMART e spazio
    def _security(self, now: float) -> None:
        if now - self._last_sec < 300:
            return
        self._last_sec = now
        for fn in (netsec.read_ssh, netsec.watch_ports, disks.sample_io, disks.check_fs):
            try:
                fn()
            except Exception:
                log.exception("controllo periodico non riuscito: %s", fn.__name__)

    def _lan(self, now: float) -> None:
        if now - self._started < 60 or now - self._last_lan < 900:
            return
        self._last_lan = now
        netsec.scan_lan_async()

    def _daily(self, now: float) -> None:
        if now - self._started < 300:
            return
        hour = _local(now).hour
        for last, fn in (((disks.smart_last() or {}).get("ts") or 0, disks.smart_async),
                         ((disks.space_last() or {}).get("ts") or 0, disks.space_async)):
            # di notte (3-5) se è passato quasi un giorno; in ogni caso se è passato più di un giorno e mezzo
            if (now - last >= 20 * 3600 and 3 <= hour < 6) or now - last >= 36 * 3600:
                fn()

    def _quiet_end(self, now: float) -> None:
        if not alerts.quiet_now(now=now):
            alerts.send_held_digest(alerts.take_held())


scheduler = Scheduler()

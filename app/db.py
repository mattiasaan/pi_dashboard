"""SQLite: campioni grezzi (ogni ~10 s, pochi ore), aggregati al minuto (30 giorni), eventi, impostazioni."""
import json
import sqlite3
import threading
import time
from typing import Any

from . import config

METRIC_COLS = [
    "cpu", "mem", "swap", "temp", "load1", "disk",
    "net_rx", "net_tx", "disk_r", "disk_w", "freq",
    "fan_rpm", "fan_pct",
]

CHECK_RETENTION_DAYS = 7
INCIDENT_RETENTION_DAYS = 90
EPISODE_RETENTION_DAYS = 90
JOB_RETENTION_DAYS = 90         # azioni sui progetti (aggiornamenti), con il loro log
CTR_RAW_HOURS = 48              # CPU e memoria dei container ogni minuto; poi solo le medie orarie

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def _create(conn: sqlite3.Connection) -> None:
    cols = ", ".join(f"{c} REAL" for c in METRIC_COLS)
    conn.executescript(f"""
        CREATE TABLE IF NOT EXISTS metrics_raw (ts INTEGER PRIMARY KEY, {cols});
        CREATE TABLE IF NOT EXISTS metrics_1m  (ts INTEGER PRIMARY KEY, {cols}, cpu_max REAL, temp_max REAL);
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts INTEGER NOT NULL, level TEXT NOT NULL, kind TEXT NOT NULL, message TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, kind TEXT NOT NULL,
            target TEXT NOT NULL, interval INTEGER NOT NULL DEFAULT 60, enabled INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS check_results (
            check_id INTEGER NOT NULL, ts INTEGER NOT NULL, ok INTEGER NOT NULL, ms REAL, err TEXT,
            PRIMARY KEY (check_id, ts));
        CREATE TABLE IF NOT EXISTS incidents (
            id INTEGER PRIMARY KEY AUTOINCREMENT, check_id INTEGER NOT NULL,
            start INTEGER NOT NULL, end INTEGER, err TEXT);
        CREATE INDEX IF NOT EXISTS idx_incidents_check ON incidents(check_id, start);
        CREATE TABLE IF NOT EXISTS episodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER,
            updated INTEGER NOT NULL, threshold REAL, peak REAL, avg REAL, procs TEXT NOT NULL DEFAULT '[]',
            interrupted INTEGER NOT NULL DEFAULT 0);
        CREATE INDEX IF NOT EXISTS idx_episodes_start ON episodes(start);
        CREATE TABLE IF NOT EXISTS ctr_raw (ts INTEGER NOT NULL, name TEXT NOT NULL, cpu REAL, mem REAL, PRIMARY KEY (name, ts));
        CREATE INDEX IF NOT EXISTS idx_ctr_raw_ts ON ctr_raw(ts);
        CREATE TABLE IF NOT EXISTS ctr_1h (ts INTEGER NOT NULL, name TEXT NOT NULL, cpu REAL, cpu_max REAL, mem REAL,
            mem_max REAL, PRIMARY KEY (name, ts));
        CREATE INDEX IF NOT EXISTS idx_ctr_1h_ts ON ctr_1h(ts);
        CREATE TABLE IF NOT EXISTS devices (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, ip TEXT, created INTEGER NOT NULL, last_seen INTEGER NOT NULL,
            expires INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs (
            name TEXT PRIMARY KEY, project TEXT NOT NULL, action TEXT NOT NULL, started INTEGER NOT NULL, ended INTEGER,
            ok INTEGER, exit_code INTEGER, log TEXT NOT NULL DEFAULT '');
        CREATE INDEX IF NOT EXISTS idx_jobs_started ON jobs(started);
        CREATE TABLE IF NOT EXISTS ssh_log (ts INTEGER NOT NULL, ok INTEGER NOT NULL, user TEXT, ip TEXT, how TEXT,
            PRIMARY KEY (ts, ok, user, ip));
        CREATE TABLE IF NOT EXISTS lan_devices (mac TEXT PRIMARY KEY, ip TEXT, host TEXT, label TEXT NOT NULL DEFAULT '',
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL, known INTEGER NOT NULL DEFAULT 0,
            randomized INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS disk_io (day TEXT NOT NULL, dev TEXT NOT NULL, rd INTEGER NOT NULL DEFAULT 0,
            wr INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, dev));
        CREATE TABLE IF NOT EXISTS space_hist (day TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, bytes INTEGER,
            PRIMARY KEY (day, kind, name));
    """)
    # migrazioni: colonne aggiunte dopo la prima versione
    for table in ("metrics_raw", "metrics_1m"):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for col in METRIC_COLS:
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} REAL")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(checks)")}
    if "opts" not in cols:          # opzioni dei controlli (metodo, parola chiave, JSON, timeout, ...)
        conn.execute("ALTER TABLE checks ADD COLUMN opts TEXT NOT NULL DEFAULT '{}'")
    if "paused_until" not in cols:  # manutenzione: niente controlli né avvisi fino a quest'ora
        conn.execute("ALTER TABLE checks ADD COLUMN paused_until INTEGER")
    conn.commit()


def init(path=None) -> None:
    global _conn
    if _conn is not None:
        _conn.close()
    _conn = sqlite3.connect(str(path or config.DB_PATH), check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    _conn.execute("PRAGMA journal_mode=WAL")
    _conn.execute("PRAGMA synchronous=NORMAL")
    _create(_conn)
    # memoria dei container salvata come 0 quando Docker non la forniva: era «sconosciuta», non zero
    _conn.execute("UPDATE ctr_raw SET mem = NULL WHERE mem = 0")
    _conn.execute("UPDATE ctr_1h SET mem = NULL, mem_max = NULL WHERE mem_max = 0")
    _conn.commit()


def _c() -> sqlite3.Connection:
    if _conn is None:
        init()
    return _conn  # type: ignore[return-value]


def insert_raw(ts: int, m: dict[str, float | None]) -> None:
    with _lock:
        c = _c()
        c.execute(
            f"INSERT OR REPLACE INTO metrics_raw (ts, {','.join(METRIC_COLS)}) VALUES (?{',?' * len(METRIC_COLS)})",
            [ts] + [m.get(k) for k in METRIC_COLS],
        )
        c.commit()


def insert_minute(ts: int, m: dict[str, float | None], cpu_max: float | None, temp_max: float | None) -> None:
    with _lock:
        c = _c()
        c.execute(
            f"INSERT OR REPLACE INTO metrics_1m (ts, {','.join(METRIC_COLS)}, cpu_max, temp_max) "
            f"VALUES (?{',?' * (len(METRIC_COLS) + 2)})",
            [ts] + [m.get(k) for k in METRIC_COLS] + [cpu_max, temp_max],
        )
        c.commit()


def prune(now: int | None = None) -> None:
    now = now or int(time.time())
    with _lock:
        c = _c()
        c.execute("DELETE FROM metrics_raw WHERE ts < ?", (now - config.RAW_RETENTION_HOURS * 3600,))
        c.execute("DELETE FROM metrics_1m WHERE ts < ?", (now - config.RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM events WHERE ts < ?", (now - config.RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM check_results WHERE ts < ?", (now - CHECK_RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM incidents WHERE end IS NOT NULL AND end < ?", (now - INCIDENT_RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM episodes WHERE end IS NOT NULL AND end < ?", (now - EPISODE_RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM ctr_raw WHERE ts < ?", (now - CTR_RAW_HOURS * 3600,))
        c.execute("DELETE FROM ctr_1h WHERE ts < ?", (now - config.RETENTION_DAYS * 86400,))
        c.execute("DELETE FROM devices WHERE expires < ?", (now,))
        c.execute("DELETE FROM ssh_log WHERE ts < ?", (now - 90 * 86400,))
        c.execute("DELETE FROM disk_io WHERE day < date(?, 'unixepoch', '-400 days')", (now,))
        c.execute("DELETE FROM space_hist WHERE day < date(?, 'unixepoch', '-400 days')", (now,))
        c.execute("DELETE FROM jobs WHERE started < ? AND name NOT IN (SELECT name FROM jobs ORDER BY started DESC LIMIT 50)",
                  (now - JOB_RETENTION_DAYS * 86400,))
        c.commit()


def history(seconds: int, max_points: int = 360, now: int | None = None) -> dict[str, Any]:
    """Serie storica con al massimo ~max_points punti (media per bucket)."""
    now = now or int(time.time())
    since = now - seconds
    # fino a 6 ore: campioni grezzi; oltre: aggregati al minuto
    use_raw = seconds <= config.RAW_RETENTION_HOURS * 3600
    table = "metrics_raw" if use_raw else "metrics_1m"
    base = int(config.SAMPLE_INTERVAL) if use_raw else 60
    bucket = max(base, int(seconds / max_points))
    bucket = max(bucket // base, 1) * base
    avg = ", ".join(f"AVG({c}) AS {c}" for c in METRIC_COLS)
    extra = "" if use_raw else ", MAX(cpu_max) AS cpu_max, MAX(temp_max) AS temp_max"
    sql = (
        f"SELECT (ts / {bucket}) * {bucket} AS t, {avg}{extra} FROM {table} "
        f"WHERE ts >= ? GROUP BY t ORDER BY t"
    )
    with _lock:
        rows = _c().execute(sql, (since,)).fetchall()
    series: dict[str, list] = {"t": []}
    for c in METRIC_COLS + ([] if use_raw else ["cpu_max", "temp_max"]):
        series[c] = []
    for r in rows:
        series["t"].append(r["t"])
        for c in series:
            if c == "t":
                continue
            v = r[c]
            series[c].append(None if v is None else round(v, 2))
    return {"bucket": bucket, "source": "raw" if use_raw else "1m", "series": series}


def add_event(level: str, kind: str, message: str, ts: int | None = None) -> None:
    with _lock:
        c = _c()
        c.execute("INSERT INTO events (ts, level, kind, message) VALUES (?,?,?,?)",
                  (ts or int(time.time()), level, kind, message))
        c.commit()


def events(limit: int = 200, level: str | None = None, kind: str | None = None) -> list[dict]:
    q = "SELECT id, ts, level, kind, message FROM events"
    args: list = []
    where = []
    if level:
        where.append("level = ?")
        args.append(level)
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with _lock:
        return [dict(r) for r in _c().execute(q, args).fetchall()]


def delete_events(level: str | None = None, kind: str | None = None) -> int:
    """Cancella gli eventi (tutti, o solo quelli di una gravità e/o di un'origine). Ritorna quanti."""
    q, where, args = "DELETE FROM events", [], []
    if level:
        where.append("level = ?")
        args.append(level)
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if where:
        q += " WHERE " + " AND ".join(where)
    with _lock:
        c = _c()
        n = c.execute(q, args).rowcount
        c.commit()
    return n


# ---------------------------------------------------------------- episodi di carico (CPU o memoria alte a lungo)
def _episode_row(r) -> dict:
    d = dict(r)
    try:
        d["procs"] = json.loads(d.get("procs") or "[]")
    except ValueError:
        d["procs"] = []
    d["interrupted"] = bool(d.get("interrupted"))
    return d


def episode_open(kind: str, start: int, threshold: float, now: int) -> int:
    with _lock:
        c = _c()
        cur = c.execute("INSERT INTO episodes (kind, start, updated, threshold) VALUES (?,?,?,?)", (kind, start, now, threshold))
        c.commit()
        return int(cur.lastrowid)


def episode_update(ep_id: int, updated: int, peak: float | None, avg: float | None, procs: list,
                   end: int | None = None) -> None:
    with _lock:
        c = _c()
        c.execute("UPDATE episodes SET updated=?, peak=?, avg=?, procs=?, end=? WHERE id=?",
                  (updated, peak, avg, json.dumps(procs), end, ep_id))
        c.commit()


def episodes(since: int, until: int | None = None, limit: int = 200) -> list[dict]:
    """Episodi che toccano l'intervallo [since, until], i più recenti prima (anche quelli in corso)."""
    until = until or int(time.time())
    with _lock:
        rows = _c().execute("SELECT * FROM episodes WHERE start <= ? AND (end IS NULL OR end >= ?) "
                            "ORDER BY start DESC LIMIT ?", (until, since, limit)).fetchall()
    return [_episode_row(r) for r in rows]


def close_dangling_episodes() -> list[dict]:
    """Episodi rimasti aperti da un riavvio (della dashboard o del Raspberry): finiscono all'ultimo aggiornamento."""
    with _lock:
        c = _c()
        rows = c.execute("SELECT * FROM episodes WHERE end IS NULL").fetchall()
        c.execute("UPDATE episodes SET end = updated, interrupted = 1 WHERE end IS NULL")
        c.commit()
    out = []
    for r in rows:
        d = _episode_row(r)
        d.update(end=d["updated"], interrupted=True)
        out.append(d)
    return out


def get_setting(key: str, default: Any = None) -> Any:
    with _lock:
        r = _c().execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(r["value"]) if r else default


def set_setting(key: str, value: Any) -> None:
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)", (key, json.dumps(value)))
        c.commit()


def stats() -> dict[str, int]:
    with _lock:
        c = _c()
        out = {t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("metrics_raw", "metrics_1m", "events")}
    try:
        out["db_bytes"] = config.DB_PATH.stat().st_size
    except OSError:
        out["db_bytes"] = 0
    return out


# ---------------------------------------------------------------- controlli di raggiungibilità
def _check_row(r) -> dict:
    d = dict(r)
    try:
        d["opts"] = json.loads(d.get("opts") or "{}")
    except ValueError:
        d["opts"] = {}
    return d


def add_check(name: str, kind: str, target: str, interval: int, opts: dict | None = None) -> int:
    with _lock:
        c = _c()
        cur = c.execute("INSERT INTO checks (name, kind, target, interval, opts) VALUES (?,?,?,?,?)",
                        (name, kind, target, interval, json.dumps(opts or {})))
        c.commit()
        return int(cur.lastrowid)


def update_check(check_id: int, name: str, kind: str, target: str, interval: int, opts: dict) -> bool:
    with _lock:
        c = _c()
        cur = c.execute("UPDATE checks SET name=?, kind=?, target=?, interval=?, opts=? WHERE id=?",
                        (name, kind, target, interval, json.dumps(opts), check_id))
        c.commit()
        return cur.rowcount > 0


def list_checks() -> list[dict]:
    with _lock:
        return [_check_row(r) for r in _c().execute("SELECT * FROM checks ORDER BY id").fetchall()]


def open_incident(check_id: int, start: int, err: str | None) -> int:
    with _lock:
        c = _c()
        cur = c.execute("INSERT INTO incidents (check_id, start, err) VALUES (?,?,?)", (check_id, start, err))
        c.commit()
        return int(cur.lastrowid)


def open_incident_id(check_id: int) -> int | None:
    with _lock:
        r = _c().execute("SELECT id FROM incidents WHERE check_id=? AND end IS NULL ORDER BY id DESC LIMIT 1",
                         (check_id,)).fetchone()
    return r["id"] if r else None


def close_incident(check_id: int, end: int) -> int | None:
    """Chiude l'incidente aperto; ritorna la durata in secondi."""
    with _lock:
        c = _c()
        r = c.execute("SELECT id, start FROM incidents WHERE check_id=? AND end IS NULL ORDER BY id DESC LIMIT 1",
                      (check_id,)).fetchone()
        if not r:
            return None
        c.execute("UPDATE incidents SET end=? WHERE check_id=? AND end IS NULL", (end, check_id))
        c.commit()
        return max(0, end - r["start"])


def incidents(check_id: int, limit: int = 20) -> list[dict]:
    with _lock:
        rows = _c().execute("SELECT start, end, err FROM incidents WHERE check_id=? ORDER BY start DESC LIMIT ?",
                            (check_id, limit)).fetchall()
    return [dict(r) for r in rows]


def check_latency(check_id: int, since: int) -> list[dict]:
    with _lock:
        rows = _c().execute("SELECT ts, ok, ms FROM check_results WHERE check_id=? AND ts>=? ORDER BY ts",
                            (check_id, since)).fetchall()
    return [dict(r) for r in rows]


def check_stats(check_id: int, since: int) -> dict:
    with _lock:
        r = _c().execute("SELECT AVG(ms) AS avg, MIN(ms) AS mn, MAX(ms) AS mx FROM check_results "
                         "WHERE check_id=? AND ts>=? AND ok=1 AND ms IS NOT NULL", (check_id, since)).fetchone()
    return {"avg": None if r["avg"] is None else round(r["avg"], 1),
            "min": r["mn"], "max": r["mx"]}


def delete_check(check_id: int) -> bool:
    with _lock:
        c = _c()
        cur = c.execute("DELETE FROM checks WHERE id=?", (check_id,))
        c.execute("DELETE FROM check_results WHERE check_id=?", (check_id,))
        c.execute("DELETE FROM incidents WHERE check_id=?", (check_id,))
        c.commit()
        return cur.rowcount > 0


def set_check_pause(check_id: int, until: int | None) -> bool:
    with _lock:
        c = _c()
        cur = c.execute("UPDATE checks SET paused_until=? WHERE id=?", (until, check_id))
        c.commit()
        return cur.rowcount > 0


def set_check_enabled(check_id: int, enabled: bool) -> bool:
    with _lock:
        c = _c()
        cur = c.execute("UPDATE checks SET enabled=? WHERE id=?", (1 if enabled else 0, check_id))
        c.commit()
        return cur.rowcount > 0


def insert_check_result(check_id: int, ts: int, ok: bool, ms: float | None, err: str | None) -> None:
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO check_results (check_id, ts, ok, ms, err) VALUES (?,?,?,?,?)",
                  (check_id, ts, 1 if ok else 0, ms, err))
        c.commit()


def check_results(check_id: int, limit: int = 60) -> list[dict]:
    with _lock:
        rows = _c().execute("SELECT ts, ok, ms, err FROM check_results WHERE check_id=? ORDER BY ts DESC LIMIT ?",
                            (check_id, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def check_uptime(check_id: int, since: int) -> float | None:
    """Percentuale di controlli riusciti da `since`; None se non ci sono dati."""
    with _lock:
        r = _c().execute("SELECT COUNT(*) AS n, SUM(ok) AS good FROM check_results WHERE check_id=? AND ts>=?",
                         (check_id, since)).fetchone()
    return None if not r["n"] else round(100.0 * (r["good"] or 0) / r["n"], 2)


# ---------------------------------------------------------------- stime e backup
def disk_forecast(now: int | None = None, days: int = 14) -> dict | None:
    """Regressione lineare sull'uso del disco; None se i dati coprono meno di 2 giorni."""
    now = now or int(time.time())
    with _lock:
        rows = _c().execute("SELECT ts, disk FROM metrics_1m WHERE ts >= ? AND disk IS NOT NULL ORDER BY ts",
                            (now - days * 86400,)).fetchall()
    if len(rows) < 2 or rows[-1]["ts"] - rows[0]["ts"] < 2 * 86400:
        return None
    xs = [(r["ts"] - rows[0]["ts"]) / 86400 for r in rows]
    ys = [r["disk"] for r in rows]
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0
    current = sum(ys[-30:]) / len(ys[-30:])
    out = {"current": round(current, 1), "slope_per_day": round(slope, 3), "days_to_full": None}
    if slope > 0.01:
        out["days_to_full"] = max(0, round((100 - current) / slope))
    return out


def backup_to(path) -> None:
    """Copia consistente del database (anche mentre è in uso)."""
    with _lock:
        dest = sqlite3.connect(str(path))
        try:
            _c().backup(dest)
        finally:
            dest.close()


# ---------------------------------------------------------------- CPU e memoria per container
def insert_ctr(ts: int, rows: list[tuple[str, float | None, float | None]]) -> None:
    if not rows:
        return
    with _lock:
        c = _c()
        c.executemany("INSERT OR REPLACE INTO ctr_raw (ts, name, cpu, mem) VALUES (?,?,?,?)", [(ts, *r) for r in rows])
        c.commit()


def rollup_ctr_hour(hour: int) -> None:
    """Medie e massimi dell'ora che inizia a `hour` (si può ripetere: sovrascrive)."""
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO ctr_1h (ts, name, cpu, cpu_max, mem, mem_max) "
                  "SELECT ?, name, AVG(cpu), MAX(cpu), AVG(mem), MAX(mem) FROM ctr_raw WHERE ts >= ? AND ts < ? GROUP BY name",
                  (hour, hour, hour + 3600))
        c.commit()


def ctr_history(seconds: int, max_points: int = 240, now: int | None = None) -> dict[str, Any]:
    """Per ogni container la serie di CPU (% di un core) e memoria (byte): ogni minuto fino a 24 ore, poi per ora."""
    now = now or int(time.time())
    since = now - seconds
    table, base = ("ctr_raw", 60) if seconds <= 86400 else ("ctr_1h", 3600)
    bucket = max(base, int(seconds / max_points) // base * base)
    with _lock:
        rows = _c().execute(f"SELECT (ts / {bucket}) * {bucket} AS t, name, AVG(cpu) AS cpu, AVG(mem) AS mem FROM {table} "
                            f"WHERE ts >= ? GROUP BY t, name ORDER BY t", (since,)).fetchall()
    ts = sorted({r["t"] for r in rows})
    idx = {t: i for i, t in enumerate(ts)}
    series: dict[str, dict] = {}
    for r in rows:
        s = series.setdefault(r["name"], {"cpu": [None] * len(ts), "mem": [None] * len(ts)})
        i = idx[r["t"]]
        s["cpu"][i] = None if r["cpu"] is None else round(r["cpu"], 2)
        s["mem"][i] = None if r["mem"] is None else round(r["mem"])
    return {"bucket": bucket, "t": ts, "series": series}


# ---------------------------------------------------------------- numeri per il riepilogo periodico
def period_stats(since: int, until: int) -> dict:
    with _lock:
        c = _c()
        m = c.execute("SELECT AVG(cpu) AS cpu, MAX(cpu_max) AS cpu_max, AVG(mem) AS mem, MAX(mem) AS mem_max, "
                      "MAX(temp_max) AS temp_max, MIN(disk) AS disk_min, MAX(disk) AS disk_max, COUNT(*) AS n "
                      "FROM metrics_1m WHERE ts >= ? AND ts < ?", (since, until)).fetchone()
        ev = {r["level"]: r["n"] for r in c.execute("SELECT level, COUNT(*) AS n FROM events WHERE ts >= ? AND ts < ? "
                                                    "GROUP BY level", (since, until))}
        inc = [dict(r) for r in c.execute("SELECT check_id, start, end, err FROM incidents WHERE start < ? AND "
                                          "(end IS NULL OR end >= ?)", (until, since))]
    return {"metrics": dict(m), "events": ev, "incidents": inc}


# ---------------------------------------------------------------- dispositivi ricordati (verifica in due passaggi)
def device_add(dev_id: str, name: str, ip: str, now: int, expires: int) -> None:
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO devices (id, name, ip, created, last_seen, expires) VALUES (?,?,?,?,?,?)",
                  (dev_id, name, ip, now, now, expires))
        c.commit()


def device_get(dev_id: str) -> dict | None:
    with _lock:
        r = _c().execute("SELECT * FROM devices WHERE id=?", (dev_id,)).fetchone()
    return dict(r) if r else None


def device_touch(dev_id: str, now: int, ip: str | None = None) -> None:
    with _lock:
        c = _c()
        c.execute("UPDATE devices SET last_seen=?, ip=COALESCE(?, ip) WHERE id=?", (now, ip, dev_id))
        c.commit()


def device_list() -> list[dict]:
    with _lock:
        return [dict(r) for r in _c().execute("SELECT * FROM devices ORDER BY last_seen DESC").fetchall()]


def device_delete(dev_id: str) -> bool:
    with _lock:
        c = _c()
        n = c.execute("DELETE FROM devices WHERE id=?", (dev_id,)).rowcount
        c.commit()
    return n > 0


# ---------------------------------------------------------------- azioni sui progetti (aggiornamenti) e il loro log
def job_save(rec: dict) -> None:
    with _lock:
        c = _c()
        c.execute("INSERT OR REPLACE INTO jobs (name, project, action, started, ended, ok, exit_code, log) VALUES (?,?,?,?,?,?,?,?)",
                  (rec["name"], rec["project"], rec.get("action", "full"), rec["started"], rec.get("ended"),
                   None if rec.get("ok") is None else int(bool(rec["ok"])), rec.get("exit_code"), rec.get("log", "")))
        c.commit()


def _job_row(r, with_log: bool) -> dict:
    d = dict(r)
    d["ok"] = None if d["ok"] is None else bool(d["ok"])
    if not with_log:
        d.pop("log", None)
    return d


def jobs_list(project: str | None = None, limit: int = 100) -> list[dict]:
    q, args = "SELECT * FROM jobs", []
    if project is not None:
        q += " WHERE project = ?"
        args.append(project)
    q += " ORDER BY started DESC LIMIT ?"
    args.append(limit)
    with _lock:
        return [_job_row(r, False) for r in _c().execute(q, args).fetchall()]


def job_get(name: str) -> dict | None:
    with _lock:
        r = _c().execute("SELECT * FROM jobs WHERE name=?", (name,)).fetchone()
    return _job_row(r, True) if r else None


# ---------------------------------------------------------------- sicurezza: accessi SSH e dispositivi nella rete
def ssh_add(entries: list[dict]) -> None:
    with _lock:
        c = _c()
        c.executemany("INSERT OR IGNORE INTO ssh_log (ts, ok, user, ip, how) VALUES (?,?,?,?,?)",
                      [(e["ts"], int(e["ok"]), e["user"], e["ip"], e.get("how", "")) for e in entries])
        c.commit()


def ssh_list(since: int, ok: bool | None = None, limit: int = 5000) -> list[dict]:
    q, args = "SELECT ts, ok, user, ip, how FROM ssh_log WHERE ts >= ?", [since]
    if ok is not None:
        q += " AND ok = ?"
        args.append(int(ok))
    q += " ORDER BY ts DESC LIMIT ?"
    args.append(limit)
    with _lock:
        return [{**dict(r), "ok": bool(r["ok"])} for r in _c().execute(q, args).fetchall()]


def lan_devices() -> list[dict]:
    with _lock:
        rows = _c().execute("SELECT * FROM lan_devices ORDER BY known, last_seen DESC").fetchall()
    return [{**dict(r), "known": bool(r["known"]), "randomized": bool(r["randomized"])} for r in rows]


def lan_upsert(mac: str, ip: str, host: str, now: int, known: bool | None = None, randomized: bool | None = None,
               new: bool = False) -> None:
    with _lock:
        c = _c()
        if new:
            c.execute("INSERT OR IGNORE INTO lan_devices (mac, ip, host, first_seen, last_seen, known, randomized) "
                      "VALUES (?,?,?,?,?,?,?)", (mac, ip, host, now, now, int(bool(known)), int(bool(randomized))))
        else:
            c.execute("UPDATE lan_devices SET ip=?, host=?, last_seen=? WHERE mac=?", (ip, host, now, mac))
        c.commit()


def lan_update(mac: str, known: bool | None = None, label: str | None = None) -> bool:
    sets, args = [], []
    if known is not None:
        sets.append("known=?")
        args.append(int(known))
    if label is not None:
        sets.append("label=?")
        args.append(label)
    if not sets:
        return bool(_c().execute("SELECT 1 FROM lan_devices WHERE mac=?", (mac,)).fetchone())
    with _lock:
        c = _c()
        n = c.execute(f"UPDATE lan_devices SET {', '.join(sets)} WHERE mac=?", (*args, mac)).rowcount
        c.commit()
    return n > 0


def lan_delete(mac: str) -> bool:
    with _lock:
        c = _c()
        n = c.execute("DELETE FROM lan_devices WHERE mac=?", (mac,)).rowcount
        c.commit()
    return n > 0


# ---------------------------------------------------------------- dischi: scritture al giorno e spazio nel tempo
def disk_io_add(rows: list[tuple[str, str, int, int]]) -> None:
    with _lock:
        c = _c()
        c.executemany("INSERT INTO disk_io (day, dev, rd, wr) VALUES (?,?,?,?) "
                      "ON CONFLICT(day, dev) DO UPDATE SET rd = rd + excluded.rd, wr = wr + excluded.wr", rows)
        c.commit()


def disk_io_summary(days: int = 7) -> dict:
    """Per disco: scritto e letto oggi, e la media al giorno degli ultimi `days` giorni completi."""
    with _lock:
        rows = _c().execute("SELECT day, dev, rd, wr FROM disk_io ORDER BY day DESC LIMIT 2000").fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        d = out.setdefault(r["dev"], {"days": []})
        d["days"].append({"day": r["day"], "rd": r["rd"], "wr": r["wr"]})
    for d in out.values():
        today, past = d["days"][0], d["days"][1:days + 1]
        d.update(today_write=today["wr"], today_read=today["rd"], days_count=len(past),
                 avg_write=sum(x["wr"] for x in past) / len(past) if past else None,
                 avg_read=sum(x["rd"] for x in past) / len(past) if past else None)
        d["days"] = d["days"][:31]
    return out


def space_add(rows: list[tuple[str, str, str, int]]) -> None:
    with _lock:
        c = _c()
        c.executemany("INSERT OR REPLACE INTO space_hist (day, kind, name, bytes) VALUES (?,?,?,?)", rows)
        c.commit()


def space_at(ts: int) -> dict:
    """I valori dell'ultimo giorno misurato prima di `ts` (per calcolare la crescita): {(tipo, nome): byte}."""
    with _lock:
        c = _c()
        r = c.execute("SELECT MAX(day) AS d FROM space_hist WHERE day <= date(?, 'unixepoch')", (ts,)).fetchone()
        if not r or not r["d"]:
            return {}
        rows = c.execute("SELECT kind, name, bytes FROM space_hist WHERE day = ?", (r["d"],)).fetchall()
    return {(x["kind"], x["name"]): x["bytes"] for x in rows}


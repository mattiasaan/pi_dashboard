"""Episodi di carico (Storico), novità del Monitor (lento, manutenzione, progetti, avvisi silenziati) e pulizia degli eventi."""
import socket
import time

import psutil
import pytest

from app import alerts, db, episodes
from app import monitor as mon
from tests.test_api import authed, client  # noqa: F401  (fixture)

MB = 1024 ** 2


def _settings(**over):
    return lambda: {**alerts.DEFAULTS, **over}


def _procs(heavy="ffmpeg", cpu=70.0, rss=300 * MB):
    return lambda: [{"pid": 10, "name": heavy, "cmd": f"/usr/bin/{heavy} -i video.mov", "user": "root", "cpu": cpu, "rss": rss},
                    {"pid": 11, "name": "bash", "cmd": "bash", "user": "pi", "cpu": 0.0, "rss": 4 * MB},
                    {"pid": 12, "name": "python3", "cmd": "python3 bot.py", "user": "pi", "cpu": 6.0, "rss": 50 * MB}]


def _run(tr, t0, seconds, cpu=10.0, mem=40.0, step=2):
    t = t0
    while t < t0 + seconds:
        tr.feed({"cpu": cpu, "mem": mem}, t)
        t += step
    return t


# ------------------------------------------------------------------ episodi
def test_long_cpu_episode_is_recorded_with_its_processes(fresh_db):
    tr = episodes.Tracker(_settings(), _procs(), origin_fn=lambda pid: {"container": "immich_server"} if pid == 10 else {})
    t = _run(tr, 1000, 12 * 60, cpu=95)                       # 12 minuti oltre l'85%
    assert db.episodes(0, 10 ** 10)[0]["end"] is None         # in corso: già salvato (sopravvive a un riavvio)
    _run(tr, t, 120, cpu=20)                                  # poi scende: si chiude dopo 90 s
    [ep] = db.episodes(0, 10 ** 10)
    assert ep["kind"] == "cpu" and ep["end"] - ep["start"] >= 12 * 60 - 2 and not ep["interrupted"]
    assert ep["avg"] == 95 and ep["peak"] == 95 and ep["threshold"] == 85
    top = ep["procs"][0]
    ncpu = psutil.cpu_count() or 1
    assert (top["name"], top["container"], top["cpu"], top["cores"]) == ("ffmpeg", "immich_server", 70.0, round(70 * ncpu / 100, 2))
    assert [p["name"] for p in ep["procs"]] == ["ffmpeg", "python3"]           # bash non ha contribuito
    [ev] = db.events(kind="load")
    assert ev["level"] == "warn" and ev["message"].startswith("CPU oltre 85% per 12 min (media 95%, picco 95%): soprattutto ffmpeg (")
    assert "container immich_server" in ev["message"]


def test_short_peaks_are_ignored_and_brief_dips_do_not_split(fresh_db):
    tr = episodes.Tracker(_settings(), _procs())
    t = _run(tr, 1000, 5 * 60, cpu=99)                        # 5 minuti: troppo breve
    t = _run(tr, t, 200, cpu=10)
    assert db.episodes(0, 10 ** 10) == [] and db.events(kind="load") == []
    t = _run(tr, t, 6 * 60, cpu=95)
    t = _run(tr, t, 60, cpu=50)                               # un calo di un minuto non lo interrompe
    t = _run(tr, t, 6 * 60, cpu=95)
    _run(tr, t, 200, cpu=10)
    [ep] = db.episodes(0, 10 ** 10)
    assert ep["end"] - ep["start"] >= 13 * 60 - 2 and 85 < ep["avg"] < 95


def test_memory_episode_ranks_processes_by_memory(fresh_db):
    tr = episodes.Tracker(_settings(ep_minutes=5), _procs("java", cpu=2.0, rss=2900 * MB), origin_fn=lambda pid: {"unit": "minecraft"})
    t = _run(tr, 1000, 6 * 60, mem=93)
    _run(tr, t, 120, mem=60)
    [ep] = db.episodes(0, 10 ** 10)
    assert ep["kind"] == "mem" and ep["procs"][0]["name"] == "java" and ep["procs"][0]["rss"] == 2900 * MB
    assert "Memoria oltre 85% per 6 min" in db.events(kind="load")[0]["message"]
    assert "java (fino a 2,8 GB, servizio minecraft)" in db.events(kind="load")[0]["message"]


def test_episode_left_open_by_a_restart_is_closed_as_interrupted(fresh_db):
    tr = episodes.Tracker(_settings(), _procs())
    _run(tr, 1000, 11 * 60, cpu=97)                           # il Raspberry si blocca qui
    episodes.Tracker(_settings(), _procs()).start()           # riavvio
    [ep] = db.episodes(0, 10 ** 10)
    assert ep["interrupted"] and ep["end"] == ep["updated"]
    assert db.events(kind="load")[0]["message"].endswith("Interrotto da un riavvio della dashboard o del Raspberry")


def test_episodes_can_be_turned_off_and_thresholds_changed(fresh_db):
    tr = episodes.Tracker(_settings(episodes=False), _procs())
    _run(tr, 1000, 15 * 60, cpu=100, mem=100)
    assert db.episodes(0, 10 ** 10) == []
    tr = episodes.Tracker(_settings(ep_cpu=50, ep_minutes=1), _procs())
    t = _run(tr, 1000, 90, cpu=60)
    _run(tr, t, 100, cpu=10)
    assert len(db.episodes(0, 10 ** 10)) == 1


def test_fan_columns_are_added_to_an_old_database(tmp_path):
    import sqlite3
    old = tmp_path / "old.db"
    cols = ", ".join(f"{c} REAL" for c in db.METRIC_COLS if not c.startswith("fan_"))
    con = sqlite3.connect(old)
    con.executescript(f"CREATE TABLE metrics_raw (ts INTEGER PRIMARY KEY, {cols}); "
                      f"CREATE TABLE metrics_1m (ts INTEGER PRIMARY KEY, {cols}, cpu_max REAL, temp_max REAL);")
    con.close()
    db.init(old)
    db.insert_raw(1_800_000_000, {"cpu": 5.0, "fan_rpm": 3100.0, "fan_pct": 40.0})
    h = db.history(3600, now=1_800_000_100)
    assert h["series"]["fan_rpm"] == [3100.0] and h["series"]["fan_pct"] == [40.0]


# ------------------------------------------------------------------ monitor
def _mon(answers, sink):
    it = iter(answers)
    return mon.Monitor(runner=lambda k, t, **kw: next(it), notify=lambda lvl, kind, msg, ts=None, **kw: sink.append((lvl, msg)))


def test_slow_responses_alert_once_and_recover(fresh_db):
    sink = []
    m = _mon([(True, 900.0, None), (True, 950.0, None), (True, 990.0, None), (True, 120.0, None)], sink)
    db.add_check("API", "http", "http://x", 60, {"slow_ms": 500, "retries": 2})
    m.tick(1000)
    assert not sink                                           # una risposta lenta sola non basta
    m.tick(1060)
    assert sink == [("warn", "«API» risponde lentamente: 950 ms (soglia 500 ms)")]
    m.tick(1120)
    assert len(sink) == 1
    m.tick(1180)
    assert sink[-1] == ("info", "«API» risponde di nuovo in tempo (120 ms)")


def test_maintenance_skips_checks_and_silences_alerts(fresh_db):
    sink = []
    m = _mon([(False, None, "timeout")] * 5, sink)
    cid = db.add_check("Sito", "http", "http://x", 60, {"retries": 1})
    now = time.time()
    db.set_check_pause(cid, int(now) + 3600)
    m.tick(now)
    m.tick(now + 600)
    assert db.check_results(cid) == []                         # niente controlli in manutenzione
    m.run_now(cid)                                             # «Controlla ora» a mano: registra, ma senza avvisi
    assert len(db.check_results(cid)) == 1 and not sink
    assert db.open_incident_id(cid) is None                    # un fermo previsto non è un'interruzione
    db.set_check_pause(cid, None)
    m.tick(now + 4000)
    assert sink == [("warn", "«Sito» non è raggiungibile (timeout)")]


def test_muted_check_keeps_the_event_without_notifying(fresh_db):
    sink = []
    m = _mon([(False, None, "timeout")], sink)
    db.add_check("Prova", "tcp", "127.0.0.1:1", 60, {"retries": 1, "notify": False})
    m.tick(1000)
    assert not sink
    assert db.events(kind="monitor")[0]["message"] == "«Prova» non è raggiungibile (timeout)"


# ------------------------------------------------------------------ API
@pytest.fixture()
def tcp_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(5)
    yield s.getsockname()[1]
    s.close()


def test_pause_resume_and_run_all_via_api(authed, tcp_port):
    cid = authed.post("/api/checks", json={"name": "Pausa", "kind": "tcp", "target": f"127.0.0.1:{tcp_port}",
                                           "options": {"group": "Progetto X", "slow_ms": 5000}}).json()["id"]
    r = authed.post("/api/checks-pause", json={"ids": [cid], "minutes": 60})
    assert r.status_code == 200 and r.json()["paused_until"] > 0
    c = next(x for x in authed.get("/api/checks").json()["checks"] if x["id"] == cid)
    assert c["paused"] and c["opts"]["group"] == "Progetto X" and c["opts"]["slow_ms"] == 5000 and c["slow"] is False
    assert any("«Pausa» in manutenzione per 1 ora" in e["message"] for e in authed.get("/api/events?kind=monitor").json()["events"])
    assert authed.post("/api/checks-pause", json={"ids": [cid], "minutes": 0}).json()["paused_until"] is None
    assert not next(x for x in authed.get("/api/checks").json()["checks"] if x["id"] == cid)["paused"]
    assert authed.post("/api/checks-pause", json={"ids": [cid], "minutes": 60 * 24 * 8}).status_code == 400
    assert authed.post("/api/checks-pause", json={"ids": [999999], "minutes": 10}).status_code == 404
    assert authed.post("/api/checks-run").json()["count"] >= 1
    authed.delete(f"/api/checks/{cid}")


def test_delete_events_all_or_filtered(authed):
    db.add_event("warn", "container", "uno")
    db.add_event("info", "container", "due")
    db.add_event("warn", "alert", "tre")
    r = authed.delete("/api/events?level=warn&kind=container")
    assert r.json()["deleted"] >= 1
    msgs = [e["message"] for e in authed.get("/api/events").json()["events"]]
    assert "uno" not in msgs and "due" in msgs and "tre" in msgs
    assert any(m.endswith("dalla dashboard (solo quelli del filtro)") for m in msgs)
    assert authed.delete("/api/events").json()["deleted"] >= 3
    evs = authed.get("/api/events").json()["events"]
    # resta la riga che dice quando è stato svuotato (più, al limite, eventi nuovi dei thread in esecuzione)
    assert evs[-1]["message"].startswith("Cancellati ") and evs[-1]["kind"] == "system"
    assert not {"due", "tre"} & {e["message"] for e in evs}
    assert authed.delete("/api/events", headers={"X-Requested-With": ""}).status_code == 403


def test_episodes_api(authed):
    eid = db.episode_open("cpu", 1_000, 85, 2_000)
    db.episode_update(eid, 2_000, 99.0, 93.0, [{"pid": 1, "name": "x", "cpu": 50.0, "cores": 2.0, "rss": 1}], end=None)
    d = authed.get("/api/episodes?range=30d").json()
    assert d["settings"] == {"episodes": True, "ep_cpu": 85, "ep_mem": 85, "ep_minutes": 10}
    assert any(e["id"] == eid and e["end"] is None for e in d["episodes"])       # in corso: si vede sempre
    assert authed.get("/api/episodes?range=boh").status_code == 400
    h = authed.get("/api/history?range=1h").json()["series"]
    assert "fan_rpm" in h and "fan_pct" in h
    db.episode_update(eid, 2_000, 99.0, 93.0, [], end=2_000)                     # non lasciarlo aperto agli altri test

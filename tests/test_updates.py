"""Aggiornamenti dei progetti, storico dei container, riepilogo periodico, ore silenziose e backup settimanale."""
import gzip
import os
import sqlite3
import time
from datetime import datetime, timezone

import pytest

from app import alerts, backup, config, db, report, scheduler, system, updates
from tests import fake_docker
from tests.test_api import authed, client  # noqa: F401  (fixture)

UTC = timezone.utc


@pytest.fixture()
def host(tmp_path, monkeypatch):
    """Un finto filesystem del Raspberry con due progetti Compose (repository git) e Docker simulato."""
    for p in ("immich", "pi-dashboard"):
        d = tmp_path / "home" / "pi" / p
        (d / ".git").mkdir(parents=True)
        (d / "docker-compose.yml").write_text("services: {}\n")
    monkeypatch.setattr(config, "HOST_ROOT", str(tmp_path))
    fake_docker.install(monkeypatch)
    return tmp_path


@pytest.fixture()
def utc(monkeypatch):
    monkeypatch.setattr(system, "_tz", UTC)


# ------------------------------------------------------------------ aggiornamenti
def test_parse_scan_reads_apt_and_git():
    apt, git = updates.parse_scan(fake_docker.SCAN_OUTPUT + "\n##GIT rotto\nfatal: could not read Username\n##END")
    assert apt["count"] == 2 and apt["packages"][0] == {"name": "libssl3", "to": "3.0.15-1~deb12u1", "from": "3.0.14-1~deb12u2"}
    assert git["immich"]["behind"] is True and git["immich"]["branch"] == "main"
    assert git["pi-dashboard"]["behind"] is False
    assert git["rotto"]["behind"] is None and "could not read Username" in git["rotto"]["error"]


def test_scan_finds_new_images_code_and_packages(fresh_db, host):
    st = updates.scan()
    assert st["error"] is None and st["apt"]["count"] == 2
    imm, dash = st["projects"]["immich"], st["projects"]["pi-dashboard"]
    assert imm["available"] and imm["git"]["behind"] and imm["images_update"] == 1          # redis:7 e commit nuovi
    assert not dash["available"]
    img = {i["container"]: i for i in st["images"]}
    assert img["immich_redis"]["update"] is True and img["pihole"]["update"] is False
    assert img["pi-dashboard"].get("local_build") and img["home-assistant"]["error"] == "manifest unknown"
    assert [c for c in fake_docker.STATE["calls"] if c[0] == "job"] == [("job", "scan", "host")]
    assert fake_docker.STATE["jobs"] == []                       # il container del controllo viene tolto
    ov = updates.overview()
    assert ov["count"] == 1 and ov["projects"]["immich"]["updatable"]
    assert not ov["projects"][""]["updatable"] and "Compose" in ov["projects"][""]["why"]


def test_update_script_quotes_everything():
    p = {"name": "sito", "working_dir": "/home/pi/il mio sito; rm -rf /", "config_files": ["/home/pi/x/compose.yml"],
         "git": True, "owner": "pi", "home": "/home/pi"}
    s = updates.update_script(p, git_pull=True, pull_images=True, build=True)
    assert "cd '/home/pi/il mio sito; rm -rf /'" in s
    assert "runuser -u pi -- env HOME=/home/pi" in s and "git pull --ff-only" in s
    assert "$DC -p sito -f /home/pi/x/compose.yml pull --ignore-pull-failures" in s
    assert "up -d --build" in s and s.startswith("set -e")
    s = updates.update_script({**p, "git": False}, git_pull=True, pull_images=False, build=False)
    assert "git pull" not in s and " pull " not in s and "up -d 2>&1" in s


def test_update_runs_and_is_recorded(fresh_db, host):
    fake_docker.STATE["job_output"]["update"] = (fake_docker.UPDATE_OUTPUT, 0, 3600)    # resta in corso
    job = updates.start_update("immich")
    assert updates.job_log(job)["running"] is True and updates.job_log(job)["log"].startswith("Cartella: /home/pi/immich")
    with pytest.raises(updates.Busy):
        updates.start_update("immich")                           # uno alla volta
    fake_docker.STATE["jobs"][0]["secs"] = 0                     # finito
    [rec] = updates.poll_jobs()
    assert rec["ok"] and rec["project"] == "immich" and "Aggiornamento completato" in rec["log"]
    assert fake_docker.STATE["jobs"] == [] and updates.job_log(job)["ok"] is True
    assert any("«immich»: aggiornamento completo riuscito" in e["message"] for e in db.events(kind="update"))
    with pytest.raises(LookupError):
        updates.start_update("non-esiste")
    with pytest.raises(PermissionError):
        updates.start_update("")                                 # container senza Compose


def test_failed_update_is_a_critical_event(fresh_db, host):
    fake_docker.STATE["job_output"]["update"] = ("▶ git pull\nerror: Your local changes would be overwritten", 1, 0)
    updates.start_update("pi-dashboard", git_pull=True, pull_images=False, build=True)
    [rec] = updates.poll_jobs()
    assert not rec["ok"]
    ev = db.events(kind="update")[0]
    assert ev["level"] == "crit" and "Your local changes would be overwritten" in ev["message"]


def test_updates_api(authed, host):
    d = authed.get("/api/updates").json()
    assert "immich" in d["projects"] and d["enabled"] is True
    r = authed.post("/api/updates/projects/immich", json={"git": True, "images": True, "build": True})
    assert r.status_code == 200
    log = authed.get(f"/api/updates/jobs/{r.json()['job']}").json()
    assert log["project"] == "immich"
    assert authed.post("/api/updates/projects/nessuno", json={}).status_code == 404
    assert authed.get("/api/updates/jobs/pidash-inesistente").status_code == 404
    assert authed.post("/api/updates/projects/immich", json={}, headers={"X-Requested-With": ""}).status_code == 403
    updates.poll_jobs()


# ------------------------------------------------------------------ storico dei container
def test_container_history_minutes_and_hours(fresh_db):
    t0 = 1_800_000_000 // 3600 * 3600
    for i in range(120):
        db.insert_ctr(t0 + i * 60, [("immich", 50.0 + i % 2, 1000.0), ("redis", 2.0, 50.0)])
    db.rollup_ctr_hour(t0)
    db.rollup_ctr_hour(t0 + 3600)
    h = db.ctr_history(3 * 3600, now=t0 + 2 * 3600)
    assert h["bucket"] == 60 and len(h["t"]) == 120 and set(h["series"]) == {"immich", "redis"}
    assert h["series"]["redis"]["mem"][0] == 50
    w = db.ctr_history(7 * 86400, now=t0 + 2 * 3600)
    assert w["bucket"] >= 3600 and w["series"]["immich"]["cpu"][0] == 50.5


# ------------------------------------------------------------------ orari: backup, riepilogo, ore silenziose
def _ts(y, mo, d, h, mi):
    return datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp()


def test_weekly_and_daily_targets(utc):
    s = {**alerts.DEFAULTS, "summary": "weekly", "summary_day": 0, "summary_time": "09:00"}
    mon = _ts(2026, 12, 7, 9, 30)                                 # lunedì 7 dicembre, 9:30
    assert scheduler.last_target(s, "summary", mon) == _ts(2026, 12, 7, 9, 0)
    assert scheduler.last_target(s, "backup", mon) == _ts(2026, 12, 7, 8, 55)
    assert scheduler.last_target(s, "backup", _ts(2026, 12, 7, 8, 54)) == _ts(2026, 11, 30, 8, 55)
    assert scheduler.last_target(s, "summary", _ts(2026, 12, 9, 12, 0)) == _ts(2026, 12, 7, 9, 0)
    d = {**s, "summary": "daily"}
    assert scheduler.last_target(d, "summary", _ts(2026, 12, 9, 8, 0)) == _ts(2026, 12, 8, 9, 0)
    assert scheduler.next_runs(s, mon) == {"backup": int(_ts(2026, 12, 14, 8, 55)), "summary": int(_ts(2026, 12, 14, 9, 0))}
    assert scheduler.last_target({**s, "summary": "off"}, "summary", mon) is None


def test_scheduler_runs_backup_then_summary_once(fresh_db, utc, monkeypatch):
    calls = []
    monkeypatch.setattr(scheduler.backup, "run", lambda reason: calls.append(("backup", reason)))
    monkeypatch.setattr(scheduler.report, "send", lambda kind, now=None: calls.append(("summary", kind)))
    sc = scheduler.Scheduler()
    sc._timed(_ts(2026, 12, 6, 12, 0))                           # prima volta: niente invii a sorpresa
    sc._timed(_ts(2026, 12, 7, 8, 54))
    assert calls == []
    sc._timed(_ts(2026, 12, 7, 8, 56))
    sc._timed(_ts(2026, 12, 7, 8, 58))
    assert calls == [("backup", "settimanale")]
    sc._timed(_ts(2026, 12, 7, 9, 0))
    sc._timed(_ts(2026, 12, 7, 9, 5))
    assert calls == [("backup", "settimanale"), ("summary", "weekly")]
    sc._timed(_ts(2026, 12, 14, 22, 0))                          # Pi spento al mattino: il backup si recupera, il riepilogo no
    assert calls[-1] == ("backup", "settimanale") and len(calls) == 3


def test_quiet_hours_hold_warnings_and_send_them_later(fresh_db, utc, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "telegram_enabled", lambda: True)
    monkeypatch.setattr(alerts, "send_telegram", sent.append)
    monkeypatch.setattr(alerts.time, "time", lambda: _ts(2026, 12, 7, 2, 0))
    db.set_setting("alerts", {**alerts.DEFAULTS, "quiet": True, "quiet_start": "23:00", "quiet_end": "07:30"})
    assert alerts.quiet_now() and not alerts.quiet_now(now=_ts(2026, 12, 7, 8, 0)) and alerts.quiet_now(now=_ts(2026, 12, 7, 23, 0))
    alerts.take_held()
    alerts.notify("warn", "monitor", "«NAS» non è raggiungibile")
    alerts.notify("crit", "alert", "Temperatura critica: 85°C")
    assert sent == ["🔴 Raspberry: Temperatura critica: 85°C"]        # di notte solo i critici
    assert len(db.events()) == 2                                   # gli eventi si registrano comunque
    alerts.send_held_digest(alerts.take_held())
    assert sent[-1].startswith("🌙 Raspberry: durante le ore silenziose (1):") and "«NAS» non è raggiungibile" in sent[-1]


def test_settings_validation_for_times_and_choices():
    assert alerts.validate_settings({"summary": "daily", "summary_time": "7:05", "quiet": 1}) == \
        {"summary": "daily", "summary_time": "07:05", "quiet": True}
    for bad in ({"summary": "monthly"}, {"summary_time": "25:00"}, {"quiet_end": "7"}, {"summary_day": 7}):
        with pytest.raises(ValueError):
            alerts.validate_settings(bad)


# ------------------------------------------------------------------ backup e riepilogo
def test_backup_is_compressed_checked_and_pruned(fresh_db, tmp_path, monkeypatch, utc):
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bk")
    db.add_event("info", "system", "dato da salvare")
    res = backup.run("di prova")
    assert res["ok"] and res["kept"] == 1
    raw = gzip.decompress((tmp_path / "bk" / res["name"]).read_bytes())
    (tmp_path / "copia.db").write_bytes(raw)
    con = sqlite3.connect(tmp_path / "copia.db")
    assert con.execute("SELECT message FROM events").fetchone()[0] == "dato da salvare"
    con.close()
    now = time.time()
    for i in range(60):                                          # 60 settimane di backup finti
        f = tmp_path / "bk" / f"raspberry-2025{i // 28 + 1:02d}{i % 28 + 1:02d}-0855.db.gz"
        f.write_bytes(b"x")
        os.utime(f, (now - (i + 1) * 7 * 86400, now - (i + 1) * 7 * 86400))
    removed = backup.prune(now)
    left = backup.list_backups()
    assert len(left) <= backup.KEEP_MAX and removed >= 7
    assert all(now - b["ts"] <= backup.KEEP_DAYS * 86400 for b in left)
    for bad in ("../metrics.db", "raspberry-2025.db.gz", "metrics.db"):
        with pytest.raises(LookupError):
            backup.path_for(bad)
    assert db.get_setting("backup_last")["ok"]


def test_summary_text(fresh_db, utc, monkeypatch):
    monkeypatch.setattr(config, "DOCKER_ENABLED", False)
    now = int(_ts(2026, 12, 7, 9, 0))
    for i in range(60):
        db.insert_minute(now - 86400 + i * 60, {"cpu": 20.0, "mem": 40.0, "temp": 50.0, "disk": 41.0}, 95.0, 71.5)
    cid = db.add_check("NAS", "tcp", "nas:445", 60)
    db.insert_check_result(cid, now - 3600, False, None, "timeout")
    db.insert_check_result(cid, now - 1800, True, 3.0, None)
    db.open_incident(cid, now - 3600, "timeout")
    db.close_incident(cid, now - 1800)
    eid = db.episode_open("cpu", now - 7200, 85, now - 5000)
    db.episode_update(eid, now - 5000, 99.0, 94.0, [{"name": "ffmpeg"}], end=now - 5000)
    db.add_event("crit", "alert", "x", now - 100)
    db.set_setting("backup_last", {"ok": True, "ts": now - 300, "size": 6 * 1024 ** 2, "kept": 12})
    t = report.build(7 * 86400, now)
    assert t.startswith("📊 Raspberry: riepilogo della settimana (30 nov - 7 dic)")
    assert "CPU media 20% (picco 95%)" in t and "temperatura max 71,5 °C" in t
    assert "NAS 50,0%, 1 interruzione, giù 30 min" in t
    assert "Episodi di carico: 1: CPU 37 min (ffmpeg)" in t and "1 critici" in t
    assert "💾 Backup: ✅ fatto il 07/12 alle 08:55 (6,0 MB), 12 conservati" in t
    res = report.send("weekly", now)                             # Telegram non configurato: resta in Sistema e negli Eventi
    assert res["sent"] == [] and "non inviato" in db.events(kind="system")[0]["message"]


def test_schedule_backup_and_container_history_api(authed, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bk")
    d = authed.get("/api/schedule").json()
    assert d["settings"]["summary"] == "weekly" and d["settings"]["backup"] is True and d["tz"]
    assert set(d["next"]) == {"backup", "summary"}
    r = authed.post("/api/backups").json()
    assert r["ok"]
    dl = authed.get(f"/api/backups/{r['name']}")
    assert dl.status_code == 200 and gzip.decompress(dl.content)[:15] == b"SQLite format 3"
    assert authed.get("/api/backups/..%2Fmetrics.db").status_code == 404
    assert authed.post("/api/summary/send").json()["text"].startswith("📊 Raspberry")
    assert authed.get("/api/history/containers?range=24h").status_code == 200
    assert authed.put("/api/settings", json={"summary": "daily", "summary_time": "20:30", "quiet": True}).status_code == 200
    assert authed.put("/api/settings", json={"summary_time": "ore 9"}).status_code == 400
    authed.put("/api/settings", json={"summary": "weekly", "summary_time": "09:00", "quiet": False})

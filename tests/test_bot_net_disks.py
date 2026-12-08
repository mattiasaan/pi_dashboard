"""Bot Telegram interattivo, sicurezza della rete di casa e salute e spazio dei dischi."""
import os
import struct
import time

import pytest

from app import alerts, config, db, disks, netsec, tgbot
from tests import fake_docker
from tests.test_api import H, authed, client  # noqa: F401  (fixture)
from tests.test_updates import host  # noqa: F401  (fixture)


class FakeApi:
    def __init__(self):
        self.calls = []

    def __call__(self, method, payload, timeout=15):
        self.calls.append((method, payload))
        return True

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


@pytest.fixture()
def bot(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_TOKEN", "123:abc")
    monkeypatch.setattr(config, "TELEGRAM_CHAT", "4242")
    monkeypatch.setattr(config, "TELEGRAM_ADMINS", "")
    return tgbot.Bot(api=FakeApi())


@pytest.fixture()
def sink(monkeypatch):
    out = []
    monkeypatch.setattr(alerts, "notify", lambda lvl, kind, msg, ts=None, actions=None: out.append((lvl, kind, msg, actions)))
    return out


def _msg(text, chat=4242, user=4242):
    return {"update_id": 1, "message": {"chat": {"id": chat}, "from": {"id": user}, "text": text}}


def _press(bot, label_part):
    """Preme il pulsante dell'ultimo messaggio che contiene label_part."""
    kb = bot.api.sent()[-1]["reply_markup"]["inline_keyboard"]
    btn = next(b for row in kb for b in row if label_part in b["text"])
    bot.handle({"update_id": 2, "callback_query": {"id": "q", "data": btn["callback_data"], "from": {"id": 4242},
                                                   "message": {"chat": {"id": 4242}}}})


# ------------------------------------------------------------------ bot
def test_only_the_configured_chat_and_group_admins(monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT", "4242")
    monkeypatch.setattr(config, "TELEGRAM_ADMINS", "")
    assert tgbot.allowed(4242, 4242) and not tgbot.allowed(999, 999)
    monkeypatch.setattr(config, "TELEGRAM_CHAT", "-100555")
    assert not tgbot.allowed(-100555, 7)                     # gruppo senza amministratori indicati
    monkeypatch.setattr(config, "TELEGRAM_ADMINS", "7, 8")
    assert tgbot.allowed(-100555, 7) and not tgbot.allowed(-100555, 9)


def test_commands_and_strangers(fresh_db, bot, monkeypatch):
    fake_docker.install(monkeypatch)
    bot.handle(_msg("/stato"))
    assert "Monitor" in bot.api.sent()[-1]["text"] and bot.api.sent()[-1]["reply_markup"]
    bot.handle(_msg("/container"))
    assert "nextcloud" in bot.api.sent()[-1]["text"]
    n = len(bot.api.sent())
    bot.handle(_msg("/ferma pihole", chat=999, user=999))           # chat sconosciuta: niente
    assert len(bot.api.sent()) == n and ("pihole", "stop") not in fake_docker.STATE["calls"]
    assert "chat non autorizzata" in db.events(kind="auth")[0]["message"]
    bot.handle(_msg("/boh"))
    assert "Non conosco" in bot.api.sent()[-1]["text"]


def test_buttons_start_and_confirmed_restart(fresh_db, bot, monkeypatch):
    fake_docker.install(monkeypatch)
    bot.handle(_msg("/container"))
    _press(bot, "Avvia nextcloud")                               # avviare non chiede conferma
    assert ("nextcloud", "start") in fake_docker.STATE["calls"]
    assert "avviato" in bot.api.sent()[-1]["text"]
    bot.handle(_msg("/riavvia pihole"))
    assert bot.api.sent()[-1]["text"].startswith("Confermi?") and ("pihole", "restart") not in fake_docker.STATE["calls"]
    _press(bot, "Sì")
    assert ("pihole", "restart") in fake_docker.STATE["calls"]
    assert any("Da Telegram: container «pihole» riavviato" in e["message"] for e in db.events(kind="telegram"))
    bot.handle({"update_id": 3, "callback_query": {"id": "q", "data": "t:inesistente", "from": {"id": 4242}, "message": {"chat": {"id": 4242}}}})
    assert bot.api.calls[-1][0] == "answerCallbackQuery" and "scaduto" in bot.api.calls[-1][1]["text"]


def test_alert_buttons_go_with_the_message(fresh_db, monkeypatch):
    sent = []
    monkeypatch.setattr(alerts, "telegram_enabled", lambda: True)
    monkeypatch.setattr(alerts, "send_telegram", lambda text, actions=None: sent.append((text, actions)))
    alerts.notify("crit", "container", "Il container «x» si è fermato", actions=[("▶ Avvia", "start", "x")])
    assert sent == [("🔴 Raspberry: Il container «x» si è fermato", [("▶ Avvia", "start", "x")])]


def test_update_from_telegram_reports_back(fresh_db, bot, host):
    from app import commands, updates
    text, _ = commands.run_action("upd_full", "immich")
    assert "avviato" in text
    tgbot.bot.api = bot.api
    tgbot.bot.jobs_done(updates.poll_jobs())
    assert "immich: aggiornamento riuscito" in bot.api.sent()[-1]["text"]


# ------------------------------------------------------------------ accessi SSH
def _utmp(typ, user, host_, ts):
    return struct.pack("<hxxi32s4s32s256shhiii4i20s", typ, 1, b"pts/0", b"ts/0", user.encode(), host_.encode(), 0, 0, 0, ts, 0,
                       0, 0, 0, 0, b"")


def test_parse_auth_log_both_formats():
    log = ("2026-12-08T10:00:01.123+01:00 pi sshd[812]: Accepted publickey for pi from 192.168.1.20 port 5222 ssh2: ED25519\n"
           "Dec  8 10:01:02 pi sshd[900]: Failed password for invalid user admin from 192.168.1.66 port 40000 ssh2\n"
           "Dec  8 10:01:03 pi sshd[900]: Invalid user oracle from 192.168.1.66 port 40001\n"
           "Dec  8 10:01:04 pi CRON[1]: pam_unix(cron:session): session opened\n")
    e = netsec.parse_auth_log(log)
    assert [(x["ok"], x["user"], x["ip"]) for x in e] == [(True, "pi", "192.168.1.20"), (False, "admin", "192.168.1.66"),
                                                          (False, "oracle", "192.168.1.66")]
    assert e[0]["how"] == "publickey"


def test_ssh_from_btmp_and_wtmp(fresh_db, tmp_path, monkeypatch, sink):
    monkeypatch.setattr(config, "HOST_ROOT", str(tmp_path))
    (tmp_path / "var" / "log").mkdir(parents=True)
    now = int(time.time())
    (tmp_path / "var/log/wtmp").write_bytes(_utmp(7, "pi", "192.168.1.20", now - 100) + _utmp(7, "pi", "", now - 90))
    (tmp_path / "var/log/btmp").write_bytes(_utmp(6, "root", "10.0.0.9", now - 50))
    assert netsec.read_ssh(now)["source"] == "btmp + wtmp"
    assert not sink                                              # la prima lettura fa da riferimento
    with open(tmp_path / "var/log/wtmp", "ab") as f:
        f.write(_utmp(7, "pi", "192.168.1.99", now - 5))         # accesso riuscito da un indirizzo nuovo
    with open(tmp_path / "var/log/btmp", "ab") as f:
        for i in range(12):
            f.write(_utmp(6, "admin", "10.0.0.9", now - 20 + i))
    netsec.read_ssh(now)
    msgs = [m for _, k, m, _ in sink if k == "security"]
    assert any("Accesso SSH riuscito per pi da 192.168.1.99" in m for m in msgs)
    assert any("13 tentativi di accesso falliti" in m and "10.0.0.9" in m for m in msgs)
    o = netsec.overview(now)
    assert o["ssh"]["failed_24h"] == 13 and o["ssh"]["top"][0]["ip"] == "10.0.0.9"


# ------------------------------------------------------------------ porte e dispositivi
def test_new_open_port_is_reported_once(fresh_db, monkeypatch, sink):
    current = [{"key": "tcp/22", "proto": "tcp", "port": 22, "scope": ["all"], "owner": "SSH", "project": "Sistema"}]
    monkeypatch.setattr(netsec, "open_ports", lambda: list(current))
    assert netsec.watch_ports() == [] and not sink
    current.append({"key": "tcp/8081", "proto": "tcp", "port": 8081, "scope": ["all"], "owner": "python3", "project": None})
    assert [p["key"] for p in netsec.watch_ports()] == ["tcp/8081"]
    assert "Nuova porta aperta sul Raspberry: tcp/8081 (python3)" in sink[-1][2] and sink[-1][3][0][1] == "port_ok"
    assert netsec.watch_ports() == []
    assert "nota" in netsec.port_ack("tcp/8081")


def test_new_device_in_the_home_network(fresh_db, monkeypatch, sink):
    import ipaddress
    arp = [{"ip": "192.168.1.1", "mac": "dc:a6:32:11:22:33", "iface": "eth0"}]
    monkeypatch.setattr(netsec, "read_arp", lambda path="": list(arp))
    monkeypatch.setattr(netsec, "lan_networks", lambda: [ipaddress.ip_network("192.168.1.0/24")])
    monkeypatch.setattr(netsec, "_names", lambda ips: {ip: "" for ip in ips})
    netsec.scan_lan(probe=False)
    assert db.lan_devices()[0]["known"] and not sink              # prima ricerca: riferimento
    arp.append({"ip": "192.168.1.57", "mac": "3a:1f:9c:77:88:99", "iface": "eth0"})
    netsec.scan_lan(probe=False)
    assert "Nuovo dispositivo nella rete di casa: 192.168.1.57" in sink[-1][2] and "MAC casuale" in sink[-1][2]
    assert "noto" in netsec.device_known("3a:1f:9c:77:88:99")
    assert all(d["known"] for d in db.lan_devices())


def test_read_arp_skips_incomplete(tmp_path):
    p = tmp_path / "arp"
    p.write_text("IP address HW type Flags HW address Mask Device\n"
                 "192.168.1.1 0x1 0x2 dc:a6:32:11:22:33 * eth0\n192.168.1.9 0x1 0x0 00:00:00:00:00:00 * eth0\n")
    assert netsec.read_arp(str(p)) == [{"ip": "192.168.1.1", "mac": "dc:a6:32:11:22:33", "iface": "eth0"}]


# ------------------------------------------------------------------ dischi
SMART_HDD = ('{"model_name": "WDC WD20", "smart_status": {"passed": true}, "temperature": {"current": 41}, "power_on_time": {"hours": 100},'
             ' "rotation_rate": 5400, "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 8}}, {"id": 197, "raw": {"value": 0}},'
             ' {"id": 199, "raw": {"value": 2}}]}}')


def test_smart_parsing_and_health():
    out = disks.parse_smart(f"##DEV /dev/sda\n{SMART_HDD}\n##DEV /dev/sdb\n"
                            '{"smartctl": {"messages": [{"string": "Device is in STANDBY mode, exit(2)"}]}}\n##END')
    a = out["/dev/sda"]
    assert a["level"] == "attenzione" and a["reallocated"] == 8 and a["temp"] == 41
    assert any("cavo" in i for i in a["issues"])
    assert out["/dev/sdb"] == {"standby": True}
    assert disks.health_of({"passed": False})["level"] == "grave"
    assert disks.health_of({"nvme_used": 85})["level"] == "attenzione"
    assert disks.health_of({"passed": True, "reallocated": 0})["level"] == "ok"


def test_writes_per_day(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(disks, "physical_disks", lambda: [{"name": "mmcblk0"}])
    disks._io_prev.clear()
    p = tmp_path / "diskstats"
    p.write_text("179 0 mmcblk0 100 0 2000 0 50 0 4000 0 0 0 0\n")
    disks.sample_io(path=str(p))
    p.write_text("179 0 mmcblk0 100 0 2000 0 80 0 6048 0 0 0 0\n")       # +2048 settori scritti = 1 MiB
    disks.sample_io(path=str(p))
    s = db.disk_io_summary()
    assert s["mmcblk0"]["today_write"] == 1024 * 1024 and s["mmcblk0"]["today_read"] == 0


def test_read_only_filesystem_alert(fresh_db, monkeypatch, sink):
    mounts = {"text": "/dev/mmcblk0p2 / ext4 rw,noatime 0 0\n"}
    real = disks._read
    monkeypatch.setattr(disks, "_read", lambda path: mounts["text"] if path.endswith("/mounts") else real(path))
    disks.check_fs()
    mounts["text"] = "/dev/mmcblk0p2 / ext4 ro,noatime 0 0\n"
    disks.check_fs()
    assert sink and sink[-1][0] == "crit" and "sola lettura" in sink[-1][2]


def test_space_by_project(fresh_db, host):
    lib = host / "home" / "pi" / "immich" / "library"
    lib.mkdir(parents=True)
    (lib / "a.jpg").write_bytes(os.urandom(50_000))
    res = disks.space_scan()
    assert res["dirs"]["/home/pi/immich/library"]["size"] >= 50_000
    ov = disks.space_overview()
    imm = next(p for p in ov["projects"] if p["name"] == "immich")
    assert {v["name"] for v in imm["volumes"]} == {"immich_data"} and imm["dirs"][0]["path"] == "/home/pi/immich/library"
    assert [v["name"] for v in ov["orphans"]] == ["vecchio_db"]


# ------------------------------------------------------------------ API
def test_security_and_disks_api(authed, monkeypatch):
    monkeypatch.setattr(netsec, "open_ports", lambda: [])
    d = authed.get("/api/security").json()
    assert set(d) >= {"ssh", "ports", "devices", "lan", "settings"}
    db.lan_upsert("aa:bb:cc:dd:ee:ff", "192.168.1.77", "", int(time.time()), new=True)
    assert authed.put("/api/security/devices/AA:BB:CC:DD:EE:FF", json={"label": "Stampante", "known": True}).status_code == 200
    assert next(x for x in db.lan_devices() if x["mac"] == "aa:bb:cc:dd:ee:ff")["label"] == "Stampante"
    assert authed.put("/api/security/devices/non-un-mac", json={"known": True}).status_code == 400
    assert authed.delete("/api/security/devices/aa:bb:cc:dd:ee:ff").status_code == 200
    assert authed.delete("/api/security/devices/aa:bb:cc:dd:ee:ff").status_code == 404
    assert "disks" in authed.get("/api/disks").json()
    t = authed.get("/api/telegram").json()
    assert t["configured"] is False and "running" in t

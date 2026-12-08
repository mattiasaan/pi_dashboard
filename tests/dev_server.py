"""Avvia la dashboard in locale con Docker simulato e uno storico sintetico (anteprima UI e collaudo)."""
import math
import os
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DASH_PASSWORD", "segreta")
os.environ.setdefault("HOST_ROOT", "/nonexistent")

from app import config, db, episodes  # noqa: E402
from tests import fake_docker  # noqa: E402

config.ensure_runtime()
db.init()
random.seed(3)
now = int(time.time())


# episodi di carico di esempio: [inizio, fine) in secondi fa, con la CPU o la memoria alte in quei momenti
EP_CPU = (2 * 3600 + 23 * 60, 2 * 3600)
EP_MEM = (26 * 3600, 25 * 3600 + 45 * 60)
EP_OLD = (5 * 86400 + 40 * 60, 5 * 86400)


def vals(t):
    day = math.sin((t % 86400) / 86400 * 2 * math.pi - 1.5)
    cpu = max(2, 18 + 14 * day + random.random() * 12)
    mem = 38 + 6 * day + random.random() * 2
    ago = now - t
    if EP_CPU[1] <= ago < EP_CPU[0] or EP_OLD[1] <= ago < EP_OLD[0]:
        cpu = 90 + random.random() * 10
    if EP_MEM[1] <= ago < EP_MEM[0]:
        mem = 88 + random.random() * 7
    temp = 44 + cpu * 0.35 + random.random() * 2
    fan = 0 if temp < 55 else min(100, (temp - 50) * 7)       # come l'Active Cooler: ferma sotto i 55 °C
    return {"cpu": cpu, "mem": mem, "swap": 3 + random.random(),
            "temp": temp, "load1": cpu / 25, "disk": 41.0,
            "net_rx": max(0, 80_000 + 400_000 * random.random() * (1 + day)), "net_tx": 30_000 + 90_000 * random.random(),
            "disk_r": 20_000 * random.random(), "disk_w": 150_000 * random.random(), "freq": 1500.0,
            "fan_rpm": round(fan * 85), "fan_pct": round(fan)}


for t in range(now - 30 * 86400, now, 60):
    if 9 * 86400 < now - t < 9.3 * 86400:       # un buco: Pi spento per un po'
        continue
    v = vals(t)
    db.insert_minute(t, v, v["cpu"] + 10, v["temp"] + 3)
for t in range(now - 6 * 3600, now, 10):
    db.insert_raw(t, vals(t))
db.add_event("warn", "alert", "Temperatura alta: 76.2°C", now - 4000)
db.add_event("info", "alert", "Rientrato: Temperatura alta", now - 3800)
db.add_event("crit", "container", "Il container «nextcloud» si è fermato (codice 137)", now - 900)
db.add_event("info", "container", "Container «pihole» riavviato dalla dashboard", now - 300)

# episodi di carico di esempio (CPU con ffmpeg di Immich, memoria con java, uno vecchio interrotto da un riavvio)
MB = 1024 ** 2
for kind, (a, b), peak, avg, procs in (
        ("cpu", EP_CPU, 100.0, 94.2, [
            {"pid": 48211, "name": "ffmpeg", "cmd": "/usr/lib/jellyfin-ffmpeg/ffmpeg -i /photos/video/IMG_4410.MOV -c:v h264 -preset veryfast",
             "user": "root", "cpu": 71.5, "cores": 2.86, "rss": 410 * MB, "container": "immich_server"},
            {"pid": 1302, "name": "python3", "cmd": "python3 /home/pi/prove/server.py", "user": "pi", "cpu": 9.8, "cores": 0.39, "rss": 60 * MB},
            {"pid": 922, "name": "node", "cmd": "node /home/pi/bot-telegram/index.js", "user": "pi", "cpu": 3.1, "cores": 0.12,
             "rss": 120 * MB, "unit": "bot-telegram"}]),
        ("mem", EP_MEM, 95.1, 90.4, [
            {"pid": 3021, "name": "java", "cmd": "java -Xmx3g -jar /srv/minecraft/server.jar nogui", "user": "pi", "cpu": 22.0,
             "cores": 0.88, "rss": 2900 * MB, "unit": "minecraft"},
            {"pid": 1210, "name": "immich", "cmd": "immich", "user": "root", "cpu": 2.0, "cores": 0.08, "rss": 640 * MB,
             "container": "immich_server"}]),
        ("cpu", EP_OLD, 100.0, 97.0, [
            {"pid": 7781, "name": "cc1plus", "cmd": "/usr/lib/gcc/aarch64-linux-gnu/12/cc1plus -O2 src/main.cpp", "user": "pi",
             "cpu": 88.0, "cores": 3.52, "rss": 900 * MB}])):
    eid = db.episode_open(kind, now - a, 85, now - b)
    db.episode_update(eid, now - b, peak, avg, procs, end=now - b)
    if (a, b) == EP_OLD:
        db._c().execute("UPDATE episodes SET interrupted = 1 WHERE id = ?", (eid,))
        db._c().commit()
    db.add_event("warn", "load", episodes.describe({"kind": kind, "start": now - a, "end": now - b, "threshold": 85,
                                                    "peak": peak, "avg": avg, "procs": procs,
                                                    "interrupted": (a, b) == EP_OLD}), now - b)

# controlli di esempio con storico, raggruppati per progetto
for name, kind, target, ok_rate, group in (("Internet", "tcp", "1.1.1.1:443", 1.0, "Rete di casa"),
                                           ("Router", "tcp", "192.168.1.1:80", 0.97, "Rete di casa"),
                                           ("Immich", "http", "https://raspbot.example.ts.net", 1.0, "immich")):
    cid = db.add_check(name, kind, target, 60, {"group": group})
    for i in range(60):
        ok = random.random() < ok_rate
        db.insert_check_result(cid, now - (60 - i) * 60, ok, 8 + random.random() * 30 if ok else None, None if ok else "timeout")
    if name == "Router":
        db.set_check_pause(cid, now + 3600)          # in manutenzione per un'ora
bad = db.add_check("NAS", "tcp", "192.168.1.50:445", 60)
for i in range(60):
    db.insert_check_result(bad, now - (60 - i) * 60, i < 40, 12.0 if i < 40 else None, None if i < 40 else "timeout")
# risponde sempre, ma oltre la soglia: diventa «Lento»
slow = db.add_check("API ricette", "http", "http://127.0.0.1:8099/api/health", 30,
                    {"group": "ricette", "slow_ms": 1, "retries": 1, "notify": False, "expect_status": "200-399"})
for i in range(60):
    db.insert_check_result(slow, now - (60 - i) * 60, True, 3 + random.random() * 4, None)
db.set_setting("autorestart", {"pihole": {"enabled": True}})

fake_docker.install()
fake_docker.STATE["containers"].append(       # un vecchio container fermo che vorrebbe la stessa porta della dashboard
    {"id": "a9b8c7d6e5f4", "name": "vecchio-sito", "image": "nginx:1.25", "status": "exited", "health": None, "state_text": "exited",
     "exit_code": 0, "started_at": "x", "restart_policy": "no", "ports": ["8080→80/tcp"], "cpu": None, "mem_used": None,
     "mem_limit": None, "is_self": False, "project": None, "service": None, "finished_at": "2026-11-02T09:00:00Z", "oom_killed": False})

# ---- aggiornamenti: due progetti Compose con repository git su un finto filesystem del Raspberry
import gzip  # noqa: E402
import tempfile  # noqa: E402

from app import backup, updates  # noqa: E402

_host = Path(tempfile.mkdtemp(prefix="pidash-host-"))
for _p in ("immich", "pi-dashboard"):
    _d = _host / "home" / "pi" / _p
    (_d / ".git").mkdir(parents=True)
    (_d / "docker-compose.yml").write_text("services: {}\n")
config.HOST_ROOT = str(_host)
fake_docker.STATE["job_output"]["update"] = (fake_docker.UPDATE_OUTPUT, 0, 8)     # dura 8 secondi, con il log che cresce
updates.scan()
db.set_setting(updates.HISTORY_KEY, [{"name": "pidash-update-pi-dashboard-1", "project": "pi-dashboard", "started": now - 90000,
                                      "ended": now - 89880, "ok": True, "exit_code": 0, "log": "✔ Aggiornamento completato"}])

# ---- storico di CPU e memoria dei container
CTRS = {"immich_server": (35, 900e6), "immich_postgres": (3, 220e6), "home-assistant": (6, 410e6), "pihole": (1.4, 96e6),
        "pi-dashboard": (0.8, 61e6)}
for t in range(now - 86400, now, 60):
    day = 1 + 0.6 * math.sin((t % 86400) / 86400 * 2 * math.pi - 1.5)
    rows = []
    for n, (cpu, mem) in CTRS.items():
        c = cpu * day * (0.7 + random.random() * 0.6)
        if n == "immich_server" and EP_CPU[1] <= now - t < EP_CPU[0]:
            c = 280 + random.random() * 40                  # ffmpeg: quasi tre core
        rows.append((n, c, mem * (0.95 + random.random() * 0.1)))
    db.insert_ctr(t, rows)
for h in range((now - 30 * 86400) // 3600 * 3600, now, 3600):
    if h < now - 86400:
        db.insert_ctr(h, [(n, cpu * (0.6 + random.random()), mem) for n, (cpu, mem) in CTRS.items()])
    db.rollup_ctr_hour(h)

# ---- backup: due vecchi e uno vero appena fatto
config.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
for _w in (2, 1):
    _f = config.BACKUP_DIR / time.strftime("raspberry-%Y%m%d-0855.db.gz", time.localtime(now - _w * 7 * 86400))
    _f.write_bytes(gzip.compress(b"x" * 1000))
    os.utime(_f, (now - _w * 7 * 86400, now - _w * 7 * 86400))
backup.run("di prova")

# ---- porte, servizi e Tailscale di esempio per la sezione Porte
from app import ports  # noqa: E402


def _sock(proto, ip, port, inode, uid=0):
    return {"proto": proto, "ip": ip, "port": port, "uid": uid, "inode": inode}


SOCKS = [_sock("tcp", "0.0.0.0", 22, 1), _sock("tcp", "0.0.0.0", 8080, 2), _sock("tcp", "127.0.0.1", 5000, 3, 1000),
         _sock("tcp", "0.0.0.0", 3000, 4, 1000), _sock("udp", "0.0.0.0", 5353, 5), _sock("tcp", "100.101.102.103", 9000, 6, 1000),
         _sock("tcp", "0.0.0.0", 80, 7), _sock("tcp", "0.0.0.0", 53, 8), _sock("udp", "0.0.0.0", 53, 9),
         _sock("tcp", "100.101.102.103", 51234, 10)]
PROCS = {300: {"pid": 300, "process": "gunicorn", "unit": "ricette", "cmd": "gunicorn ricette.wsgi --bind 127.0.0.1:5000"},
         400: {"pid": 400, "process": "node", "unit": "bot-telegram", "cmd": "node /home/pi/bot-telegram/index.js"},
         500: {"pid": 500, "process": "avahi-daemon"},
         600: {"pid": 600, "process": "python3", "cmd": "python3 /home/pi/prove/server.py"}}
ports.scan_sockets = lambda proc=None: SOCKS
ports.socket_owners = lambda inodes, proc=None: {3: 300, 4: 400, 5: 500, 6: 600}
ports.proc_info = lambda pid, proc=None: PROCS.get(pid, {"pid": pid})
ports.host_users = lambda: {0: "root", 1000: "pi"}


def _tailscale(containers, host):
    status = {"BackendState": "Running", "MagicDNSSuffix": "tail1234.ts.net",
              "Self": {"DNSName": "raspberrypi.tail1234.ts.net.", "HostName": "raspberrypi", "Online": True,
                       "TailscaleIPs": ["100.101.102.103", "fd7a:115c:a1e0::1"]}}
    node = ports.node_from_status(status, "host", "host")
    serves = ports.parse_serve({
        "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}, "10000": {"HTTPS": True}},
        "Web": {"raspberrypi.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}},
                "raspberrypi.tail1234.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}},
                "raspberrypi.tail1234.ts.net:10000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:6000"}}}},
        "AllowFunnel": {"raspberrypi.tail1234.ts.net:8443": True}}, node, {"192.168.1.20"})
    side = ports.node_from_status({"BackendState": "Running", "Self": {"DNSName": "foto.tail1234.ts.net.", "Online": True,
                                                                       "TailscaleIPs": ["100.90.12.7"]}},
                                  "ctr:ts-immich", "container", {"name": "ts-immich", "project": "immich"})
    side["members"] = ["immich_postgres"]
    serves += ports.parse_serve({"TCP": {"443": {"HTTPS": True}},
                                 "Web": {"foto.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:2283"}}}}}, side)
    for n in (node, side):
        n["ports"] = sorted({s["port"] for s in serves if s["node"] == n["id"]})
    return {"nodes": [node, side], "serves": serves, "host_socket": True, "errors": []}


ports.tailscale_scan = _tailscale
db.set_setting(ports.USER_KEY, {
    "port:tcp/7000": {"project": "Sito personale", "manual": True, "note": "Per il nuovo sito, ancora da avviare"},
    "port:tcp/3000": {"project": "Bot Telegram", "note": "Riceve i webhook del bot"},
    "ts:https://nas.tail1234.ts.net": {"project": "NAS", "manual": True, "target": "Synology DSM, porta 5001"},
})
db.add_check("Dashboard via Tailscale", "http", "https://raspberrypi.tail1234.ts.net", 60, {"group": "pi-dashboard"})

# ---- sicurezza: accessi SSH, porte e dispositivi di esempio
from app import disks, netsec, system  # noqa: E402

db.ssh_add([{"ts": now - 7200, "ok": True, "user": "pi", "ip": "192.168.1.20", "how": "publickey"},
            {"ts": now - 86400 * 3, "ok": True, "user": "pi", "ip": "100.101.102.110", "how": "publickey"}]
           + [{"ts": now - 600 - i * 30, "ok": False, "user": u, "ip": "192.168.1.66", "how": ""}
              for i, u in enumerate(["root", "admin", "pi", "ubuntu", "root", "test", "oracle", "pi", "root", "user", "git", "root"])])
db.set_setting(netsec.KNOWN_IPS_KEY, ["192.168.1.20", "100.101.102.110"])
db.set_setting(netsec.STATE_KEY, {"ssh_source": "btmp + wtmp", "lan_baseline": True, "lan_scan": now - 300, "lan_nets": ["192.168.1.0/24"]})
for mac, ip, host, known, rnd, age in (("dc:a6:32:11:22:33", "192.168.1.1", "router.lan", True, False, 90),
                                       ("a4:83:e7:44:55:66", "192.168.1.20", "macbook.lan", True, False, 60),
                                       ("3a:1f:9c:77:88:99", "192.168.1.31", "", True, True, 30),
                                       ("b8:27:eb:aa:bb:cc", "192.168.1.50", "nas.lan", True, False, 120),
                                       ("5c:cf:7f:de:ad:01", "192.168.1.57", "", False, False, 0)):
    db.lan_upsert(mac, ip, host, now - age * 86400, known=known, randomized=rnd, new=True)
    db.lan_upsert(mac, ip, host, now - (3600 if mac.startswith("b8") else 120))
netsec.scan_lan = lambda now=None, probe=True: {"seen": 4, "new": 0, "nets": ["192.168.1.0/24"]}
netsec.watch_ports()                                       # riferimento: le porte di adesso sono note
_kp = db.get_setting(netsec.PORTS_KEY)
_kp["tcp/9000"]["ack"] = False                             # una «nuova»
db.set_setting(netsec.PORTS_KEY, _kp)

# ---- dischi: scheda SD e HDD USB di esempio
GB = 1024 ** 3
disks.physical_disks = lambda: [
    {"name": "mmcblk0", "dev": "/dev/mmcblk0", "kind": "Scheda SD", "size": 64 * GB, "rotational": False, "usb": False,
     "model": "SD SN64G", "sd": {"date": "03/2023", "manfid": "0x000003"}},
    {"name": "sda", "dev": "/dev/sda", "kind": "Disco (HDD) USB", "size": 2000 * GB, "rotational": True, "usb": True, "model": "WD Elements"}]
system.disk_partitions = lambda: [
    {"device": "/dev/mmcblk0p2", "mount": "/", "fstype": "ext4", "total": 58 * GB, "used": 21 * GB, "percent": 36.2},
    {"device": "/dev/sda1", "mount": "/mnt/hdd", "fstype": "ext4", "total": 1863 * GB, "used": 744 * GB, "percent": 39.9}]
db.set_setting(disks.SMART_KEY, {"ts": now - 5 * 3600, "error": None, "disks": {"/dev/sda": disks._smart_one(
    '{"model_name": "WDC WD20SDRW-11VUUS0", "serial_number": "WX12", "smart_status": {"passed": true}, "temperature": {"current": 41},'
    ' "power_on_time": {"hours": 18450}, "power_cycle_count": 820, "rotation_rate": 5400, "ata_smart_attributes": {"table": ['
    '{"id": 5, "raw": {"value": 8}}, {"id": 197, "raw": {"value": 0}}, {"id": 198, "raw": {"value": 0}}, {"id": 199, "raw": {"value": 3}}]}}')}})
for i in range(9):
    day = time.strftime("%Y-%m-%d", time.localtime(now - i * 86400))
    db.disk_io_add([(day, "mmcblk0", int(0.6 * GB), int((1.4 + random.random()) * GB)), (day, "sda", int(3 * GB), int(5 * GB))])
_home = Path(config.HOST_ROOT) / "home" / "pi"
(_home / "immich" / "library" / "2026").mkdir(parents=True, exist_ok=True)
(_home / "pi-dashboard" / "data").mkdir(parents=True, exist_ok=True)
for _i in range(20):
    (_home / "immich" / "library" / "2026" / f"IMG_{_i}.jpg").write_bytes(os.urandom(200_000))
_week = time.strftime("%Y-%m-%d", time.localtime(now - 8 * 86400))
db.space_add([(_week, "vol", "immich_data", int(2.1 * GB)), (_week, "dir", "/home/pi/immich/library", 2_000_000),
              (_week, "ctr", "immich_postgres", int(0.02 * GB))])
disks.space_scan()

# ---- verifica in due passaggi: con DEV_2FA=1 un finto bot Telegram scrive i messaggi in data/telegram.txt
if os.environ.get("DEV_2FA"):
    from app import alerts  # noqa: E402

    def _fake_tg(text, *_a, **_k):
        with open(config.DATA_DIR / "telegram.txt", "a", encoding="utf-8") as f:
            f.write(text + "\n---\n")

    alerts.telegram_enabled = lambda: True
    alerts.send_telegram_sync = _fake_tg
    alerts.send_telegram = _fake_tg

import uvicorn  # noqa: E402
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ.get("PORT", "8099")), log_level="warning")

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

from app import config, db  # noqa: E402
from tests import fake_docker  # noqa: E402

config.ensure_runtime()
db.init()
random.seed(3)
now = int(time.time())


def vals(t):
    day = math.sin((t % 86400) / 86400 * 2 * math.pi - 1.5)
    cpu = max(2, 18 + 14 * day + random.random() * 12)
    return {"cpu": cpu, "mem": 38 + 6 * day + random.random() * 2, "swap": 3 + random.random(),
            "temp": 44 + cpu * 0.35 + random.random() * 2, "load1": cpu / 25, "disk": 41.0,
            "net_rx": max(0, 80_000 + 400_000 * random.random() * (1 + day)), "net_tx": 30_000 + 90_000 * random.random(),
            "disk_r": 20_000 * random.random(), "disk_w": 150_000 * random.random(), "freq": 1500.0}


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

# controlli di esempio con storico
for name, kind, target, ok_rate in (("Internet", "tcp", "1.1.1.1:443", 1.0), ("Router", "tcp", "192.168.1.1:80", 0.97), ("Immich", "http", "https://raspbot.example.ts.net", 1.0)):
    cid = db.add_check(name, kind, target, 60)
    for i in range(60):
        ok = random.random() < ok_rate
        db.insert_check_result(cid, now - (60 - i) * 60, ok, 8 + random.random() * 30 if ok else None, None if ok else "timeout")
bad = db.add_check("NAS", "tcp", "192.168.1.50:445", 60)
for i in range(60):
    db.insert_check_result(bad, now - (60 - i) * 60, i < 40, 12.0 if i < 40 else None, None if i < 40 else "timeout")
db.set_setting("autorestart", {"pihole": {"enabled": True}})

fake_docker.install()
fake_docker.STATE["containers"].append(       # un vecchio container fermo che vorrebbe la stessa porta della dashboard
    {"id": "a9b8c7d6e5f4", "name": "vecchio-sito", "image": "nginx:1.25", "status": "exited", "health": None, "state_text": "exited",
     "exit_code": 0, "started_at": "x", "restart_policy": "no", "ports": ["8080→80/tcp"], "cpu": None, "mem_used": None,
     "mem_limit": None, "is_self": False, "project": None, "service": None, "finished_at": "2026-11-02T09:00:00Z", "oom_killed": False})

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
db.add_check("Dashboard via Tailscale", "http", "https://raspberrypi.tail1234.ts.net", 60)

import uvicorn  # noqa: E402
uvicorn.run("app.main:app", host="127.0.0.1", port=int(os.environ.get("PORT", "8099")), log_level="warning")

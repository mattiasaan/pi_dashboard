"""Sicurezza della rete di casa: accessi SSH, porte nuove sul Raspberry, dispositivi nuovi nella rete.

- Accessi SSH: dai registri che il Raspberry tiene già (auth.log se c'è, altrimenti btmp per i tentativi falliti e
  wtmp / wtmpdb per gli accessi riusciti), letti attraverso /host in sola lettura. Avviso per un accesso riuscito da un
  indirizzo mai visto e per una raffica di tentativi falliti.
- Porte: le porte raggiungibili dalla rete (sezione Porte); avviso quando se ne apre una nuova.
- Dispositivi: ogni 15 minuti un pacchetto UDP vuoto a ogni indirizzo della rete di casa (/24) fa rispondere i
  dispositivi accesi; la tabella ARP del Raspberry dice chi c'è. Avviso per un dispositivo mai visto.
"""
import ipaddress
import logging
import os
import re
import socket
import sqlite3
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import psutil

from . import alerts, db, ports, system

log = logging.getLogger("netsec")

STATE_KEY = "netsec_state"
PORTS_KEY = "net_ports"
KNOWN_IPS_KEY = "ssh_known_ips"
UTMP = struct.Struct("<hxxi32s4s32s256shhiii4i20s")        # struct utmp di glibc (384 byte, uguale su arm64 e armhf)
USER_PROCESS = 7
BURST_WINDOW, BURST_MIN = 900, 10                          # 10 tentativi falliti in 15 minuti = avviso
MAX_READ = 10 * 1024 * 1024
SKIP_IFACES = ("lo", "docker", "br-", "veth", "tailscale", "virbr", "wg", "zt", "tun")
_lan_lock = threading.Lock()


def _settings() -> dict:
    return alerts.load_settings()


def _state() -> dict:
    return db.get_setting(STATE_KEY, None) or {}


def _save_state(st: dict) -> None:
    db.set_setting(STATE_KEY, st)


# ------------------------------------------------------------------ accessi SSH
_AUTH_RE = [
    (re.compile(r"Accepted (\S+) for (\S+) from (\S+)"), True),
    (re.compile(r"Failed \S+ for (?:invalid user )?(\S+) from (\S+)"), False),
    (re.compile(r"Invalid user (\S*) from (\S+)"), False),
]
_MONTHS = {m: i + 1 for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


def _auth_ts(line: str) -> int | None:
    """Ora di una riga di auth.log: ISO (2026-12-08T10:00:01.123+01:00) o tradizionale (Dec  8 10:00:01)."""
    head = line.split(" ", 1)[0]
    try:
        return int(datetime.fromisoformat(head).timestamp())
    except ValueError:
        pass
    m = re.match(r"(\w{3})\s+(\d+) (\d\d):(\d\d):(\d\d)", line)
    if not m or m.group(1) not in _MONTHS:
        return None
    now = datetime.now(system.local_tz())
    t = now.replace(month=_MONTHS[m.group(1)], day=int(m.group(2)), hour=int(m.group(3)), minute=int(m.group(4)),
                    second=int(m.group(5)), microsecond=0)
    if t > now:
        t = t.replace(year=t.year - 1)
    return int(t.timestamp())


def parse_auth_log(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if "sshd" not in line:
            continue
        for rx, ok in _AUTH_RE:
            m = rx.search(line)
            if m:
                ts = _auth_ts(line)
                if ts:
                    g = m.groups()
                    user, ip = (g[1], g[2]) if ok else (g[0], g[1])
                    out.append({"ts": ts, "ok": ok, "user": user[:40], "ip": ip[:64], "how": g[0] if ok else ""})
                break
    return out


def parse_utmp(data: bytes, failed: bool) -> list[dict]:
    """btmp (tentativi falliti) o wtmp (accessi riusciti: solo quelli da un indirizzo remoto)."""
    out = []
    for i in range(0, len(data) - UTMP.size + 1, UTMP.size):
        rec = UTMP.unpack_from(data, i)
        typ, user, host, ts = rec[0], rec[4], rec[5], rec[9]
        host = host.split(b"\0", 1)[0].decode("utf-8", "replace")
        user = user.split(b"\0", 1)[0].decode("utf-8", "replace")
        if not ts or not host:
            continue
        if failed or typ == USER_PROCESS:
            out.append({"ts": ts, "ok": not failed, "user": user[:40], "ip": host[:64], "how": ""})
    return out


def _read_new(path: str, key: str, st: dict, align: int = 1) -> bytes | None:
    """La parte nuova di un file di registro (ricomincia da capo se è stato ruotato)."""
    try:
        s = os.stat(path)
    except OSError:
        return None
    pos = st.get(key) or {}
    off = pos.get("off", 0) if pos.get("ino") == s.st_ino and s.st_size >= pos.get("off", 0) else 0
    off = max(off, s.st_size - MAX_READ)
    off -= off % align
    with open(path, "rb") as f:
        f.seek(off)
        data = f.read(s.st_size - off)
    st[key] = {"ino": s.st_ino, "off": off + len(data) - (len(data) % align)}
    return data


def _wtmpdb(path: str, st: dict) -> list[dict] | None:
    """Debian 13 (trixie) tiene gli accessi in un database SQLite (wtmpdb) invece che in wtmp."""
    if not os.path.isfile(path):
        return None
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        rows = con.execute("SELECT ID, User, Login, RemoteHost FROM wtmp WHERE ID > ? AND Type = 3 ORDER BY ID",
                           (st.get("wtmpdb", 0),)).fetchall()
        con.close()
    except sqlite3.Error:
        return None
    if rows:
        st["wtmpdb"] = rows[-1][0]
    return [{"ts": int(r[2] / 1_000_000), "ok": True, "user": (r[1] or "")[:40], "ip": (r[3] or "")[:64], "how": ""}
            for r in rows if r[3]]


def read_ssh(now: float | None = None) -> dict:
    """Legge le righe nuove dei registri, le salva e manda gli avvisi. Ritorna la fonte usata."""
    now = now or time.time()
    st = _state()
    first = "ssh_source" not in st
    entries: list[dict] = []
    source = None
    auth = system.host_path("/var/log/auth.log")
    if os.path.isfile(auth):
        data = _read_new(auth, "authlog", st)
        if data is not None:
            entries = parse_auth_log(data.decode("utf-8", "replace"))
            source = "auth.log"
    if source is None:
        found = []
        data = _read_new(system.host_path("/var/log/btmp"), "btmp", st, UTMP.size)
        if data is not None:
            entries += parse_utmp(data, failed=True)
            found.append("btmp")
        rows = _wtmpdb(system.host_path("/var/lib/wtmpdb/wtmp.db"), st)
        if rows is not None:
            entries += rows
            found.append("wtmpdb")
        else:
            data = _read_new(system.host_path("/var/log/wtmp"), "wtmp", st, UTMP.size)
            if data is not None:
                entries += parse_utmp(data, failed=False)
                found.append("wtmp")
        source = " + ".join(found) or None
    st["ssh_source"] = source
    _save_state(st)
    if entries:
        db.ssh_add(entries)
    _ssh_alerts(entries, now, first)
    return {"source": source, "new": len(entries)}


def _ssh_alerts(entries: list[dict], now: float, first: bool) -> None:
    s = _settings()
    known = set(db.get_setting(KNOWN_IPS_KEY, []) or [])
    new_ok = [e for e in entries if e["ok"] and e["ip"] not in known]
    if new_ok:
        db.set_setting(KNOWN_IPS_KEY, sorted(known | {e["ip"] for e in new_ok})[-500:])
    if first or not s.get("sec_ssh", True):
        return                                         # la prima lettura fa solo da riferimento
    for e in {e["ip"]: e for e in new_ok if now - e["ts"] < 86400}.values():
        alerts.notify("warn", "security", f"Accesso SSH riuscito per {e['user']} da {e['ip']}: è la prima volta da questo indirizzo")
    st = _state()
    recent = db.ssh_list(since=int(now - BURST_WINDOW), ok=False)
    if len(recent) >= BURST_MIN and now - st.get("burst_alert", 0) > 3600:
        st["burst_alert"] = now
        _save_state(st)
        ips = sorted({e["ip"] for e in recent})
        users = sorted({e["user"] for e in recent if e["user"]})
        more = "…" if len(ips) > 4 else ""
        alerts.notify("warn", "security", f"SSH: {len(recent)} tentativi di accesso falliti negli ultimi 15 minuti, "
                                          f"da {', '.join(ips[:4])}{more} (utenti provati: {', '.join(users[:5]) or '-'})")


# ------------------------------------------------------------------ porte aperte verso la rete
def open_ports() -> list[dict]:
    """Porte raggiungibili da altri dispositivi (non solo dal Raspberry stesso), dalla sezione Porte."""
    ov = ports.overview()
    out = []
    for e in ov["ports"]:
        if e["state"] != "active" or not e["scope"] or e["scope"] == ["local"]:
            continue
        owner = ", ".join(o["name"] for o in e["owners"] if o.get("running")) or "sconosciuto"
        out.append({"key": f"{e['proto']}/{e['port']}", "proto": e["proto"], "port": e["port"], "scope": e["scope"],
                    "owner": owner, "project": e.get("project")})
    return out


def watch_ports(now: float | None = None) -> list[dict]:
    """Confronta con le porte già viste; avviso per quelle nuove. La prima volta fa solo da riferimento."""
    now = int(now or time.time())
    known = db.get_setting(PORTS_KEY, None)
    first = known is None
    known = known or {}
    current = open_ports()
    new = []
    for p in current:
        k = known.get(p["key"])
        if k is None:
            known[p["key"]] = {"first": now, "ack": first, "owner": p["owner"]}
            if not first:
                new.append(p)
        else:
            k["last"] = now
    db.set_setting(PORTS_KEY, known)
    if new and _settings().get("sec_ports", True):
        for p in new:
            scope = "tutte le reti" if "all" in p["scope"] else " e ".join({"lan": "rete di casa", "tailscale": "Tailscale"}.get(x, x)
                                                                         for x in p["scope"])
            alerts.notify("warn", "security", f"Nuova porta aperta sul Raspberry: {p['key']} ({p['owner']}), raggiungibile da {scope}",
                          actions=[("👍 Va bene", "port_ok", p["key"])])
    return new


def port_ack(key: str) -> str:
    known = db.get_setting(PORTS_KEY, {}) or {}
    if key not in known:
        return "Porta non trovata."
    known[key]["ack"] = True
    db.set_setting(PORTS_KEY, known)
    return f"👍 Porta {key} segnata come nota."


# ------------------------------------------------------------------ dispositivi nella rete di casa
def lan_networks() -> list[ipaddress.IPv4Network]:
    """Le reti di casa del Raspberry (al massimo /24 ciascuna: niente scansioni enormi)."""
    nets = []
    for name, addrs in psutil.net_if_addrs().items():
        if name.startswith(SKIP_IFACES):
            continue
        for a in addrs:
            if a.family != socket.AF_INET or not a.netmask:
                continue
            try:
                iface = ipaddress.ip_interface(f"{a.address}/{a.netmask}")
            except ValueError:
                continue
            if not iface.ip.is_private or iface.ip.is_loopback or iface.ip in ipaddress.ip_network("100.64.0.0/10"):
                continue
            net = iface.network if iface.network.prefixlen >= 24 else ipaddress.ip_interface(f"{iface.ip}/24").network
            if net not in nets:
                nets.append(net)
    return nets


def read_arp(path: str = "/proc/net/arp") -> list[dict]:
    out = []
    try:
        lines = open(path, encoding="ascii", errors="replace").read().splitlines()[1:]
    except OSError:
        return out
    for line in lines:
        f = line.split()
        if len(f) >= 6 and int(f[2], 16) & 0x2 and f[3] != "00:00:00:00:00:00":
            out.append({"ip": f[0], "mac": f[3].lower(), "iface": f[5]})
    return out


def _probe(nets: list) -> None:
    """Un pacchetto UDP vuoto verso la porta 9 (discard) di ogni indirizzo: basta a far rispondere all'ARP."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    try:
        for net in nets:
            for host in net.hosts():
                try:
                    s.sendto(b"", (str(host), 9))
                except OSError:
                    pass
                time.sleep(0.004)
    finally:
        s.close()


def _names(ips: list[str]) -> dict[str, str]:
    def rev(ip):
        try:
            return socket.gethostbyaddr(ip)[0]
        except (OSError, UnicodeError):
            return ""
    out = {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ip: ex.submit(rev, ip) for ip in ips[:40]}
        for ip, fu in futs.items():
            try:
                out[ip] = fu.result(timeout=3)
            except Exception:
                out[ip] = ""
    return out


def scan_lan(now: float | None = None, probe: bool = True) -> dict:
    """Chi c'è nella rete di casa. La prima scansione fa da riferimento: i dispositivi trovati sono «noti»."""
    if not _lan_lock.acquire(blocking=False):
        return {"busy": True}
    try:
        now = int(now or time.time())
        nets = lan_networks()
        if probe and nets:
            _probe(nets)
            time.sleep(2)
        seen = [a for a in read_arp() if any(ipaddress.ip_address(a["ip"]) in n for n in nets)] if nets else read_arp()
        known = {d["mac"]: d for d in db.lan_devices()}
        first = not known and not _state().get("lan_baseline")
        need_name = [a["ip"] for a in seen if a["mac"] not in known or not known[a["mac"]].get("host")]
        names = _names(need_name) if need_name else {}
        new = []
        for a in seen:
            old = known.get(a["mac"])
            if old is None:
                rnd = int(a["mac"][1], 16) & 2 == 2
                db.lan_upsert(a["mac"], a["ip"], names.get(a["ip"], ""), now, known=first, randomized=rnd, new=True)
                if not first:
                    new.append({**a, "host": names.get(a["ip"], ""), "randomized": rnd})
            else:
                db.lan_upsert(a["mac"], a["ip"], names.get(a["ip"]) or old.get("host") or "", now)
        st = _state()
        st.update(lan_baseline=True, lan_scan=now, lan_nets=[str(n) for n in nets])
        _save_state(st)
        if new and _settings().get("sec_devices", True):
            for d in new:
                who = d["host"] or ("indirizzo MAC casuale, di solito un telefono o un PC" if d["randomized"] else "nome sconosciuto")
                alerts.notify("warn", "security", f"Nuovo dispositivo nella rete di casa: {d['ip']} ({who}, {d['mac']})",
                              actions=[("👍 Lo conosco", "dev_ok", d["mac"])])
        return {"seen": len(seen), "new": len(new), "nets": [str(n) for n in nets]}
    finally:
        _lan_lock.release()


def scan_lan_async() -> bool:
    if _lan_lock.locked():
        return False
    threading.Thread(target=scan_lan, name="lan-scan", daemon=True).start()
    return True


def device_known(mac: str, label: str | None = None) -> str:
    if not db.lan_update(mac, known=True, label=label):
        return "Dispositivo non trovato."
    return "👍 Dispositivo segnato come noto."


# ------------------------------------------------------------------ riepilogo
def overview(now: float | None = None) -> dict:
    now = int(now or time.time())
    st = _state()
    s = _settings()
    fails = db.ssh_list(since=now - 86400, ok=False)
    by_ip: dict[str, dict] = {}
    for e in fails:
        x = by_ip.setdefault(e["ip"], {"ip": e["ip"], "count": 0, "users": set(), "last": 0})
        x["count"] += 1
        x["users"].add(e["user"])
        x["last"] = max(x["last"], e["ts"])
    top = sorted(by_ip.values(), key=lambda x: -x["count"])[:15]
    for x in top:
        x["users"] = sorted(u for u in x["users"] if u)[:8]
    known_ports = db.get_setting(PORTS_KEY, {}) or {}
    try:
        current = open_ports()
    except Exception:
        current = []
    plist = [{**p, "first": known_ports.get(p["key"], {}).get("first"), "new": not known_ports.get(p["key"], {}).get("ack", True)}
             for p in current]
    devs = db.lan_devices()
    for d in devs:
        d["online"] = now - d["last_seen"] < 20 * 60
    auth_fails = sum(1 for e in db.events(500, kind="auth") if e["ts"] > now - 86400 and "fallito" in e["message"])
    return {"ssh": {"source": st.get("ssh_source"), "ok": db.ssh_list(since=now - 30 * 86400, ok=True)[:30],
                    "failed_24h": len(fails), "failed_7d": len(db.ssh_list(since=now - 7 * 86400, ok=False)), "top": top},
            "ports": sorted(plist, key=lambda p: (not p["new"], p["port"])), "devices": devs,
            "lan": {"last": st.get("lan_scan"), "nets": st.get("lan_nets", []), "running": _lan_lock.locked()},
            "dashboard_failed_24h": auth_fails,
            "settings": {k: bool(s.get(k, True)) for k in ("sec_ssh", "sec_ports", "sec_devices")}}


def summary_text() -> str:
    o = overview()
    new_dev = [d for d in o["devices"] if not d["known"]]
    new_ports = [p for p in o["ports"] if p["new"]]
    unread = "" if o["ssh"]["source"] else " (registri non letti)"
    lines = ["🛡 Sicurezza", f"SSH: {o['ssh']['failed_24h']} tentativi falliti nelle ultime 24 ore{unread}"]
    if o["ssh"]["ok"]:
        e = o["ssh"]["ok"][0]
        lines.append(f"Ultimo accesso SSH: {e['user']} da {e['ip']}, {datetime.fromtimestamp(e['ts'], system.local_tz()):%d/%m %H:%M}")
    tail = f", nuove: {', '.join(p['key'] for p in new_ports)}" if new_ports else ""
    lines.append(f"Porte aperte verso la rete: {len(o['ports'])}{tail}")
    online = sum(1 for d in o["devices"] if d["online"])
    tail = f"; da controllare: {len(new_dev)}" if new_dev else ""
    lines.append(f"Dispositivi in rete: {online} accesi, {len(o['devices'])} visti{tail}")
    lines.append(f"Accessi falliti alla dashboard (24 ore): {o['dashboard_failed_24h']}")
    return "\n".join(lines)

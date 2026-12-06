"""Porte e link dei progetti sul Raspberry.

Si ricava da solo:
- le porte in ascolto sull'host (da /proc/net), con il processo, il container Docker o il servizio systemd che le usa;
- le porte pubblicate dai container, anche fermi: restano "riservate" perché al prossimo avvio serviranno di nuovo;
- Tailscale Serve e Funnel del Pi (LocalAPI di tailscaled, attraverso il suo socket) e dei container Tailscale
  "sidecar" (`tailscale serve status --json` eseguito nel container, in sola lettura).

Quello che non si può ricavare (nomi dei progetti, note, porte riservate a mano, link di altri dispositivi) lo
scrive l'utente: finisce nelle impostazioni del database, sotto la chiave "ports_user", indicizzato per voce
("port:tcp/8080" oppure "ts:" seguito dall'indirizzo del link).
"""
import ipaddress
import logging
import os
import re
import socket
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import config, db, docker_api, netguard, system

log = logging.getLogger("ports")

PROC = "/proc"                 # radice di procfs (cambia solo nei test)
USER_KEY = "ports_user"
MAX_USER = 500
EPHEMERAL = 32768              # da qui in su le porte UDP aperte sono quasi sempre di passaggio (client DNS, mDNS...)
LOCALAPI_HOST = "local-tailscaled.sock"
FUNNEL_PORTS = (443, 8443, 10000)
TS_NETS = [ipaddress.ip_network(n) for n in netguard.NETWORK_GROUPS["tailscale"].split(",")]
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1", "0.0.0.0", "::"}

# Nomi delle porte di sistema più comuni: servono quando il processo non si può identificare.
KNOWN_PORTS = {
    22: "SSH", 25: "Posta (SMTP)", 53: "DNS", 67: "DHCP", 68: "DHCP", 111: "rpcbind", 123: "NTP", 137: "NetBIOS",
    138: "NetBIOS", 139: "Samba", 323: "chrony", 445: "Samba", 631: "Stampa (CUPS)", 1900: "UPnP", 2049: "NFS",
    5353: "mDNS (Avahi)", 5355: "LLMNR", 5900: "VNC", 41641: "Tailscale",
}
# Processi e servizi systemd del sistema operativo: le loro porte stanno sotto "Sistema" e sono nascoste di base.
SYSTEM_NAMES = {
    "sshd", "ssh", "systemd", "systemd-resolve", "systemd-resolved", "systemd-network", "systemd-networkd",
    "systemd-timesyn", "systemd-timesyncd", "avahi-daemon", "rpcbind", "rpc.statd", "rpc-statd", "rpc.mountd",
    "cupsd", "cups", "cups-browsed", "chronyd", "chrony", "ntpd", "ntp", "dhcpcd", "dhclient", "NetworkManager",
    "wpa_supplicant", "tailscaled", "dockerd", "docker", "containerd", "docker-proxy", "exim4", "master", "postfix",
    "smbd", "nmbd", "smb", "nmb", "winbindd", "nfsd", "nfs-server", "connmand", "ModemManager", "bluetoothd",
    "colord", "rsyslogd", "thd", "triggerhappy", "wayvnc", "vncserver-x11-core", "Xorg", "Xwayland", "lightdm",
    "pipewire", "pulseaudio", "wireplumber", "kdeconnectd", "dnsmasq", "networking",
}


# ------------------------------------------------------------------ socket dell'host (/proc/net)
def _addr(field: str, v6: bool) -> tuple[str, int]:
    """'0100007F:1F90' -> ('127.0.0.1', 8080). Il kernel scrive ogni gruppo di 4 byte nell'ordine della CPU."""
    hexip, _, hexport = field.partition(":")
    raw = bytes.fromhex(hexip)
    if sys.byteorder == "little":
        raw = b"".join(raw[i:i + 4][::-1] for i in range(0, len(raw), 4))
    if v6:
        ip6 = ipaddress.IPv6Address(raw)
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ip6.ipv4_mapped or ip6
    else:
        ip = ipaddress.IPv4Address(raw)
    return str(ip), int(hexport, 16)


def scan_sockets(proc: str | None = None) -> list[dict]:
    """Socket TCP in ascolto e UDP aperti (non collegati a un altro host): [{proto, ip, port, uid, inode}].
    Con network_mode: host il container vede gli stessi socket del Pi."""
    proc = proc or PROC
    out, seen = [], set()
    for name, proto, v6 in (("tcp", "tcp", False), ("tcp6", "tcp", True), ("udp", "udp", False), ("udp6", "udp", True)):
        try:
            lines = Path(proc, "net", name).read_text().splitlines()[1:]
        except OSError:
            continue
        for line in lines:
            f = line.split()
            # 0A = LISTEN per TCP; 07 = socket UDP non collegato (in attesa di pacchetti)
            if len(f) < 10 or f[3] != ("0A" if proto == "tcp" else "07"):
                continue
            try:
                ip, port = _addr(f[1], v6)
                uid, inode = int(f[7]), int(f[9])
            except ValueError:
                continue
            if (proto, ip, port, inode) in seen:
                continue
            seen.add((proto, ip, port, inode))
            out.append({"proto": proto, "ip": ip, "port": port, "uid": uid, "inode": inode})
    return out


def socket_owners(inodes: set[int], proc: str | None = None) -> dict[int, int]:
    """inode del socket -> PID, leggendo i collegamenti in /proc/<pid>/fd. Senza il permesso CAP_SYS_PTRACE il
    kernel nasconde i file aperti dei processi dell'host: quei socket restano senza processo."""
    proc = proc or PROC
    found: dict[int, int] = {}
    if not inodes:
        return found
    try:
        pids = [d for d in os.listdir(proc) if d.isdigit()]
    except OSError:
        return found
    for pid in pids:
        fd_dir = os.path.join(proc, pid, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            try:
                link = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                ino = int(link[8:-1]) if link[8:-1].isdigit() else -1
                if ino in inodes and ino not in found:
                    found[ino] = int(pid)
        if len(found) == len(inodes):
            break
    return found


_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
_UNIT = re.compile(r"/([^/\n]+)\.service(?=/|$)", re.M)


def parse_cgroup(text: str) -> dict:
    """Dal file /proc/<pid>/cgroup: il container Docker (id di 64 caratteri) o il servizio systemd del processo."""
    m = _CONTAINER_ID.search(text or "")
    if m:
        return {"container_id": m.group(0)}
    units = [u for u in _UNIT.findall(text or "") if not u.startswith("user@")]
    return {"unit": units[-1]} if units else {}


def proc_info(pid: int, proc: str | None = None) -> dict:
    """Nome, comando e cgroup di un processo: file leggibili da tutti, non servono permessi speciali."""
    base = Path(proc or PROC, str(pid))
    info: dict = {"pid": pid}
    try:
        info["process"] = (base / "comm").read_text().strip()
    except OSError:
        pass
    try:
        cmd = (base / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", errors="replace").strip()
        if cmd:
            info["cmd"] = cmd[:240]
    except OSError:
        pass
    try:
        info.update(parse_cgroup((base / "cgroup").read_text()))
    except OSError:
        pass
    return info


def host_users() -> dict[int, str]:
    """uid -> nome utente, dal file /etc/passwd del Pi (quello del container conosce solo root)."""
    out: dict[int, str] = {}
    for p in (system.host_path("/etc/passwd"), "/etc/passwd"):
        try:
            lines = Path(p).read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            f = line.split(":")
            if len(f) > 2 and f[2].isdigit():
                out.setdefault(int(f[2]), f[0])
        if out:
            break
    return out


# ------------------------------------------------------------------ Tailscale
def find_socket() -> str | None:
    if config.TAILSCALE_SOCKET:
        return config.TAILSCALE_SOCKET if os.path.exists(config.TAILSCALE_SOCKET) else None
    # /var/run è un collegamento assoluto a /run: dentro /host porterebbe al /run del container, quindi si usa /run
    for p in (system.host_path("/run/tailscale/tailscaled.sock"), "/run/tailscale/tailscaled.sock",
              "/var/run/tailscale/tailscaled.sock"):
        if os.path.exists(p):
            return p
    return None


def localapi(sock: str, path: str, timeout: float = 4.0):
    """GET sulla LocalAPI di tailscaled attraverso il suo socket (lo stesso che usa il comando `tailscale`)."""
    with httpx.Client(transport=httpx.HTTPTransport(uds=sock), timeout=timeout) as c:
        r = c.get(f"http://{LOCALAPI_HOST}{path}")
        r.raise_for_status()
        return r.json()


def node_from_status(st: dict | None, nid: str, source: str, ctr: dict | None = None) -> dict:
    st = st if isinstance(st, dict) else {}
    me = st.get("Self") or {}
    tailnet = (st.get("CurrentTailnet") or {}).get("MagicDNSSuffix") or st.get("MagicDNSSuffix") or ""
    return {"id": nid, "source": source, "container": ctr["name"] if ctr else None,
            "project": (ctr.get("project") or ctr["name"]) if ctr else None,
            "dns": (me.get("DNSName") or "").rstrip("."), "hostname": me.get("HostName") or "",
            "ips": list(me.get("TailscaleIPs") or []), "online": bool(me.get("Online")),
            "state": st.get("BackendState") or "", "tailnet": tailnet, "members": [], "error": None}


def proxy_target(target: str) -> tuple[str | None, int | None]:
    """'http://127.0.0.1:8080' -> ('127.0.0.1', 8080); accetta anche '3000' e 'localhost:3000'."""
    t = (target or "").strip()
    if t.isdigit():
        return "127.0.0.1", int(t)
    try:
        u = urlsplit(t if "://" in t else "tcp://" + t)
        port = u.port
    except ValueError:
        return None, None
    if port is None:
        port = {"http": 80, "https": 443, "https+insecure": 443}.get(u.scheme)
    return u.hostname, port


def _serve(node: dict, scheme: str, port: int, url: str, path: str, kind: str, target: str, funnel,
           local_hosts: set | None, foreground: bool, service: str | None) -> dict:
    th, tp = proxy_target(target) if kind in ("proxy", "forward") else (None, None)
    local = local_hosts is not None and th is not None and (th in LOOPBACK_HOSTS or th.startswith("127.") or th in local_hosts)
    return {"key": "ts:" + url, "node": node["id"], "node_dns": node["dns"], "url": url, "scheme": scheme, "port": port,
            "path": path, "kind": kind, "target": target[:200], "target_host": th, "local_port": tp if local else None,
            "funnel": bool(funnel), "foreground": foreground, "service": service, "manual": False, "warnings": []}


def parse_serve(cfg, node: dict, local_hosts: set | None = None, foreground: bool = False,
                service: str | None = None) -> list[dict]:
    """Voci di una ServeConfig di Tailscale (`tailscale serve status --json`), una per indirizzo servito.
    local_hosts: indirizzi che significano "questo Pi" (None se la configurazione è di un altro dispositivo o di
    un container con la sua rete: in quel caso le destinazioni non sono porte del Pi)."""
    out: list[dict] = []
    if not isinstance(cfg, dict):
        return out
    tcp = {str(k): v for k, v in (cfg.get("TCP") or {}).items()}
    funnel = cfg.get("AllowFunnel") or {}
    web_ports = set()
    for hostport, web in (cfg.get("Web") or {}).items():
        host, _, p = str(hostport).rpartition(":")
        if not p.isdigit() or not host:
            continue
        port = int(p)
        web_ports.add(port)
        th = tcp.get(p) or {}
        scheme = "http" if th.get("HTTP") and not th.get("HTTPS") else "https"
        base = f"{scheme}://{host}" + ("" if port == (443 if scheme == "https" else 80) else f":{port}")
        for mount, h in sorted(((web or {}).get("Handlers") or {}).items()):
            h = h or {}
            if h.get("Proxy"):
                kind, target = "proxy", h["Proxy"]
            elif h.get("Path"):
                kind, target = "path", h["Path"]
            elif h.get("Redirect"):
                kind, target = "redirect", h["Redirect"]
            elif "Text" in h:
                kind, target = "text", str(h.get("Text") or "")[:80]
            else:
                kind, target = "other", ""
            url = base + ("" if mount in ("", "/") else mount)
            out.append(_serve(node, scheme, port, url, mount or "/", kind, str(target), funnel.get(hostport),
                              local_hosts, foreground, service))
    for p, th in tcp.items():
        if not p.isdigit() or int(p) in web_ports or not isinstance(th, dict) or not th.get("TCPForward"):
            continue
        host = node["dns"]
        if service:
            host = f"{service.removeprefix('svc:')}.{node['tailnet']}" if node.get("tailnet") else service
        scheme = "tls" if th.get("TerminateTLS") else "tcp"
        out.append(_serve(node, scheme, int(p), f"{scheme}://{host}:{p}", "", "forward", str(th["TCPForward"]),
                          funnel.get(f"{host}:{p}"), local_hosts, foreground, service))
    for name, sc in (cfg.get("Services") or {}).items():
        out += parse_serve(sc, node, local_hosts, foreground, service=str(name))
    for sc in (cfg.get("Foreground") or {}).values():          # `tailscale serve` lanciato senza --bg
        out += parse_serve(sc, node, local_hosts, True, service)
    return out


def tailscale_scan(containers: list[dict], host: dict) -> dict:
    """Nodi Tailscale (il Pi e i container sidecar) e tutto quello che servono."""
    nodes: list[dict] = []
    serves: list[dict] = []
    errors: list[str] = []
    own = {ip for ip in host.get("lan", []) + [host.get("tailscale_ip")] if ip}
    sock = find_socket()
    if sock:
        try:
            st = localapi(sock, "/localapi/v0/status?peers=false")
            cfg = localapi(sock, "/localapi/v0/serve-config")
            node = node_from_status(st, "host", "host")
            nodes.append(node)
            serves += parse_serve(cfg, node, own | set(node["ips"]) | {node["dns"]})
        except (httpx.HTTPError, OSError, ValueError) as e:
            log.warning("LocalAPI di Tailscale non raggiungibile (%s): %s", sock, e)
            errors.append("Tailscale sul Raspberry non risponde: è avviato? Prova `tailscale status` sul Pi.")

    sidecars = [c for c in containers if c.get("tailscale") and c.get("status") == "running"] if config.TAILSCALE_SIDECARS else []

    def read_sidecar(c: dict):
        base = ["tailscale", "--socket", c["ts_socket"]]
        try:
            return c, docker_api.exec_json(c["name"], base + ["status", "--json", "--peers=false"]), \
                docker_api.exec_json(c["name"], base + ["serve", "status", "--json"]), None
        except (LookupError, RuntimeError, ValueError, docker_api.DockerUnavailable) as e:
            log.warning("Tailscale nel container %s non leggibile: %s", c["name"], e)
            return c, None, None, "Non riesco a leggere Tailscale in questo container"

    if sidecars:
        with ThreadPoolExecutor(max_workers=min(4, len(sidecars))) as pool:
            results = list(pool.map(read_sidecar, sidecars))
        for c, st, cfg, err in results:
            node = node_from_status(st, f"ctr:{c['name']}", "container", c)
            node["members"] = sorted(x["name"] for x in containers
                                     if x.get("network_mode") in (f"container:{c['id']}", f"container:{c['name']}"))
            if err:
                node["error"] = err
            elif node["dns"] and any(n["dns"] == node["dns"] for n in nodes):
                continue                                    # è lo stesso tailscaled del Pi, già letto
            nodes.append(node)
            hosts = own | set(node["ips"]) if c.get("network_mode") == "host" else None
            serves += parse_serve(cfg, node, hosts)
    seen, unique = set(), []
    for s in serves:                                        # un indirizzo servito una sola volta
        if s["key"] not in seen:
            seen.add(s["key"])
            unique.append(s)
    for n in nodes:
        n["ports"] = sorted({s["port"] for s in unique if s["node"] == n["id"]})
    return {"nodes": nodes, "serves": unique, "host_socket": bool(sock), "errors": errors}


# ------------------------------------------------------------------ dati inseriti dall'utente
_user_lock = threading.Lock()
_PORT_KEY = re.compile(r"port:(tcp|udp)/(\d{1,5})")


def load_user() -> dict:
    data = db.get_setting(USER_KEY, {})
    return data if isinstance(data, dict) else {}


def _text(v, n: int, label: str) -> str:
    s = "".join(ch for ch in str(v or "") if ch.isprintable() or ch == "\n").strip()
    if len(s) > n:
        raise ValueError(f"{label}: al massimo {n} caratteri")
    return s


def clean_url(u, schemes=("http", "https")) -> str:
    """Solo indirizzi veri: niente javascript: o simili, perché diventano collegamenti nella pagina."""
    u = str(u or "").strip()
    if not u:
        return ""
    msg = "Indirizzo non valido: deve iniziare con " + " o ".join(f"{s}://" for s in schemes)
    if len(u) > 300 or any(c.isspace() or c in "<>\"'`\\" for c in u):
        raise ValueError(msg)
    try:
        p = urlsplit(u)
        port_ok = p.port is None or p.port > 0              # .port solleva ValueError se la porta non è valida
    except ValueError:
        raise ValueError(msg) from None
    if p.scheme.lower() not in schemes or not p.hostname or not port_ok:
        raise ValueError(msg)
    return u


def normalize_key(key) -> str:
    key = str(key or "").strip()
    m = _PORT_KEY.fullmatch(key)
    if m:
        if not 1 <= int(m.group(2)) <= 65535:
            raise ValueError("Porta non valida: deve essere tra 1 e 65535")
        return f"port:{m.group(1)}/{int(m.group(2))}"
    if key.startswith("ts:"):
        url = clean_url(key[3:], ("http", "https", "tcp", "tls"))
        if not url:
            raise ValueError("Indica l'indirizzo del link")
        return "ts:" + url
    raise ValueError("Voce non valida")


def save_user(body: dict) -> str:
    key = normalize_key(body.get("key"))
    is_port = key.startswith("port:")
    project = _text(body.get("project"), 60, "Nome del progetto")
    rec = {
        "project": project,
        "note": _text(body.get("note"), 300, "Nota"),
        "url": clean_url(body.get("url")) if is_port else "",
        "target": "" if is_port else _text(body.get("target"), 200, "Destinazione"),
        "hidden": bool(body.get("hidden")),
        "manual": bool(body.get("manual")),
        "funnel": bool(body.get("funnel")) and not is_port,
    }
    rec = {k: v for k, v in rec.items() if v}
    if rec.get("manual") and not project:
        raise ValueError("Indica il nome del progetto")
    with _user_lock:
        data = load_user()
        if not rec:
            data.pop(key, None)                             # niente da ricordare: torna ai dati automatici
        else:
            if key not in data and len(data) >= MAX_USER:
                raise ValueError(f"Al massimo {MAX_USER} voci")
            data[key] = rec
        db.set_setting(USER_KEY, data)
    return key


def delete_user(key) -> bool:
    try:
        key = normalize_key(key)
    except ValueError:
        return False
    with _user_lock:
        data = load_user()
        if data.pop(key, None) is None:
            return False
        db.set_setting(USER_KEY, data)
    return True


# ------------------------------------------------------------------ unione dei dati
def scope(addrs) -> list[str]:
    """Da dove si raggiunge una porta: all (tutte le interfacce), lan, tailscale, local (solo il Pi)."""
    cats = set()
    for a in addrs:
        if a in ("", "0.0.0.0", "::", "*"):
            return ["all"]
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            cats.add("lan")
            continue
        if ip.is_loopback:
            cats.add("local")
        elif any(ip in n for n in TS_NETS if n.version == ip.version):
            cats.add("tailscale")
        else:
            cats.add("lan")
    return sorted(cats, key=["lan", "tailscale", "local"].index) or ["all"]


def _ctr_owner(c: dict, detail: str) -> dict:
    return {"kind": "container", "name": c["name"], "project": c.get("project") or c["name"],
            "running": c.get("status") == "running", "status": c.get("status"), "detail": detail,
            "self": bool(c.get("is_self"))}


def _owner(info: dict, sock: dict, by_id: dict, users: dict) -> dict:
    cid = info.get("container_id")
    if info.get("self"):            # la dashboard: nel suo cgroup privato non vede il proprio id
        cid = next((k for k, c in by_id.items() if c.get("is_self")), cid)
    if cid and cid in by_id:
        return _ctr_owner(by_id[cid], "rete dell'host")
    name, pid = info.get("process"), info.get("pid")
    if info.get("unit"):
        return {"kind": "service", "name": info["unit"], "project": info["unit"], "process": name, "pid": pid,
                "cmd": info.get("cmd"), "running": True}
    user = users.get(sock["uid"], str(sock["uid"]))
    if name:
        return {"kind": "process", "name": name, "project": name, "pid": pid, "cmd": info.get("cmd"),
                "user": user, "running": True}
    guess = KNOWN_PORTS.get(sock["port"])
    if not guess and sock["port"] >= EPHEMERAL and scope([sock["ip"]]) == ["tailscale"]:
        guess = "Tailscale"                                 # peerapi di tailscaled, su una porta a caso dell'IP Tailscale
    if not guess and sock.get("inode") == 0:
        guess = "Kernel"                                    # socket del kernel (NFS, WireGuard...): nessun processo lo apre
    return {"kind": "unknown", "name": guess or f"Processo di {user}", "project": None, "user": user,
            "guess": bool(guess), "running": True}


def _is_system(o: dict) -> bool:
    if o["kind"] == "container":
        return False
    if o["kind"] == "unknown":
        return bool(o.get("guess"))
    return o["name"] in SYSTEM_NAMES or (o.get("process") or "") in SYSTEM_NAMES or o["name"].startswith("systemd-")


def build(sockets: list[dict], pids: dict, procs: dict, users: dict, containers: list[dict], ts: dict,
          user: dict) -> dict:
    """Unisce socket, container, Tailscale e dati dell'utente in un elenco di porte e di link."""
    by_id = {c["id"]: c for c in containers}
    entries: dict[tuple[str, int], dict] = {}

    def entry(proto: str, port: int) -> dict:
        if (proto, port) not in entries:
            entries[(proto, port)] = {"proto": proto, "port": port, "addrs": set(), "planned": set(),
                                      "listening": False, "owners": []}
        return entries[(proto, port)]

    def add_owner(e: dict, o: dict) -> None:
        if not any(x["kind"] == o["kind"] and x["name"] == o["name"] for x in e["owners"]):
            e["owners"].append(o)

    for s in sockets:
        e = entry(s["proto"], s["port"])
        e["addrs"].add(s["ip"])
        e["listening"] = True
        pid = pids.get(s["inode"])
        add_owner(e, _owner(procs.get(pid, {}) if pid else {}, s, by_id, users))
    hinted: dict[tuple[str, int], list[dict]] = {}
    for c in containers:
        for b in c.get("bindings") or []:
            e = entry(b["proto"], b["host_port"])
            (e["addrs"] if c.get("status") == "running" else e["planned"]).add(b["host_ip"])
            add_owner(e, _ctr_owner(c, f"porta {b['container_port']} del container" if b.get("container_port") else ""))
        if c.get("network_mode") != "host":
            continue
        for x in c.get("exposed") or []:            # rete dell'host: nessuna porta pubblicata, solo quelle dichiarate
            k = (x["proto"], x["port"])
            if c.get("status") != "running":
                add_owner(entry(*k), _ctr_owner(c, "porta dichiarata dall'immagine (rete dell'host)"))
            elif k in entries:
                hinted.setdefault(k, []).append(c)
    for k, cs in hinted.items():    # processo non identificabile su una porta dichiarata da un container in esecuzione
        active = [o for o in entries[k]["owners"] if o.get("running")]
        if active and all(o["kind"] == "unknown" for o in active):
            for c in cs:
                add_owner(entries[k], _ctr_owner(c, "probabile: porta dichiarata dall'immagine"))
    for key, rec in user.items():                           # porte riservate a mano, anche se nessuno le usa
        m = _PORT_KEY.fullmatch(key)
        if m and rec.get("manual"):
            entry(m.group(1), int(m.group(2)))

    ports, unknown = [], 0
    for (proto, port), e in sorted(entries.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        # prima chi la usa adesso, poi i container fermi che la useranno
        owners = sorted(e["owners"], key=lambda o: not o.get("running"))
        ctrs = [o for o in owners if o["kind"] == "container"]
        if any(o["running"] for o in ctrs):
            # docker-proxy e i socket senza processo di una porta pubblicata da un container attivo sono il container stesso
            owners = [o for o in owners if o["kind"] == "container" or not (
                o["kind"] == "unknown" or o.get("process") == "docker-proxy" or o["name"] == "docker-proxy")]
        rec = user.get(f"port:{proto}/{port}", {})
        if proto == "udp" and port >= EPHEMERAL and not ctrs and not rec:
            continue
        running = [o for o in owners if o.get("running")]
        system_only = bool(owners) and all(_is_system(o) for o in owners)
        auto = "Sistema" if system_only else next(
            (o["project"] for o in running or owners if o.get("project") and not _is_system(o)), None)
        state = "active" if e["listening"] or running else ("stopped" if owners else "reserved")
        warnings = []
        stopped = [o for o in ctrs if not o["running"]]
        busy = sorted({o["name"] for o in running})
        for o in stopped:
            others = [n for n in busy if n != o["name"]]
            if others:
                warnings.append(f"«{o['name']}» è fermo e non potrà ripartire: la porta è già usata da «{', '.join(others)}»")
        if not running and len(stopped) > 1:
            warnings.append(f"La usano più container fermi ({', '.join(o['name'] for o in stopped)}): ne può partire uno alla volta")
        if rec.get("manual") and rec.get("project") and running and auto and auto != "Sistema" \
                and rec["project"].strip().lower() != auto.strip().lower():
            warnings.append(f"Riservata a «{rec['project']}» ma in uso da «{auto}»")
        unknown += sum(1 for o in owners if o["kind"] == "unknown" and not o.get("guess"))
        addrs = e["addrs"] or e["planned"]
        ports.append({
            "key": f"port:{proto}/{port}", "proto": proto, "port": port, "addrs": sorted(addrs),
            "scope": scope(addrs) if addrs else [], "state": state, "owners": owners,
            "auto_project": auto, "project": rec.get("project") or auto,
            "system": system_only and not rec.get("project"), "note": rec.get("note", ""), "url": rec.get("url", ""),
            "hidden": bool(rec.get("hidden")), "manual": bool(rec.get("manual")), "user": bool(rec),
            "warnings": warnings, "serves": [],
        })

    by_port = {(p["proto"], p["port"]): p for p in ports}
    nodes = {n["id"]: n for n in ts.get("nodes", [])}
    serves = []
    for s in ts.get("serves", []):
        s = {**s, "warnings": list(s.get("warnings") or [])}
        rec = user.get(s["key"], {})
        target = by_port.get(("tcp", s["local_port"])) if s.get("local_port") else None
        auto = target["project"] if target and target["project"] != "Sistema" else None
        auto = auto or (nodes.get(s["node"]) or {}).get("project")
        if target:
            target["serves"].append(s["key"])
        if s.get("local_port") and (not target or target["state"] != "active"):
            s["warnings"].append(f"Nessun servizio in ascolto sulla porta {s['local_port']} del Raspberry")
        s.update(auto_project=auto, project=rec.get("project") or auto, note=rec.get("note", ""),
                 hidden=bool(rec.get("hidden")), user=bool(rec))
        serves.append(s)
    known = {s["key"] for s in serves}
    for key, rec in user.items():                           # link inseriti a mano (altri dispositivi, Tailscale non letto)
        if not key.startswith("ts:") or not rec.get("manual") or key in known:
            continue
        url = key[3:]
        u = urlsplit(url)
        try:
            port = u.port or {"https": 443, "http": 80}.get(u.scheme)
        except ValueError:
            port = None
        serves.append({"key": key, "node": None, "node_dns": u.hostname or "", "url": url, "scheme": u.scheme,
                       "port": port, "path": u.path or "/", "kind": "manual", "target": rec.get("target", ""),
                       "target_host": None, "local_port": None, "funnel": bool(rec.get("funnel")), "foreground": False,
                       "service": None, "manual": True, "warnings": [], "auto_project": None,
                       "project": rec.get("project"), "note": rec.get("note", ""), "hidden": bool(rec.get("hidden")),
                       "user": True})
    return {"ports": ports, "serves": serves, "nodes": list(nodes.values()), "unknown_owners": unknown}


# ------------------------------------------------------------------ raccolta con cache
_cache_lock = threading.Lock()
_cache: dict[str, tuple[float, object]] = {}


def _cached(name: str, ttl: float, fn, force: bool = False):
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(name)
        if hit and not force and now - hit[0] < ttl:
            return hit[1]
    val = fn()
    with _cache_lock:
        _cache[name] = (time.monotonic(), val)
    return val


def host_scan() -> tuple[list[dict], dict, dict]:
    socks = scan_sockets()
    pids = socket_owners({s["inode"] for s in socks})
    procs = {pid: proc_info(pid) for pid in set(pids.values())}
    if os.getpid() in procs:
        procs[os.getpid()]["self"] = True
    return socks, pids, procs


def docker_scan() -> tuple[list[dict], str | None]:
    if not config.DOCKER_ENABLED:
        return [], "Docker disabilitato"
    try:
        return docker_api.port_bindings(), None
    except docker_api.DockerUnavailable as e:
        return [], str(e)


def host_info() -> dict:
    lan = []
    for i in system.network_interfaces():
        if i["name"].startswith(("tailscale", "docker", "br-", "veth")):
            continue
        lan += [ip for ip in i["ipv4"] if not ip.startswith(("127.", "169.254.")) and scope([ip]) == ["lan"]]
    name = system._read(system.host_path("/etc/hostname")) or socket.gethostname()
    return {"hostname": name, "lan": lan, "tailscale_ip": netguard.find_tailscale_ip(config.TAILSCALE_INTERFACE)}


CAP_SYS_PTRACE = 19


def has_ptrace(proc=None) -> bool | None:
    """Se il container ha il permesso CAP_SYS_PTRACE (bit 19 di CapEff). None se non si sa (non Linux)."""
    try:
        with open(os.path.join(proc or PROC, "self", "status"), encoding="ascii", errors="replace") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    return bool(int(line.split()[1], 16) >> CAP_SYS_PTRACE & 1)
    except (OSError, ValueError, IndexError):
        pass
    return None


def overview(force: bool = False) -> dict:
    socks, pids, procs = _cached("host", 5, host_scan, force)
    containers, docker_error = _cached("docker", 10, docker_scan, force)
    host = _cached("hostinfo", 60, host_info, force)
    ts = _cached("tailscale", 30, lambda: tailscale_scan(containers, host), force)
    users = _cached("users", 300, host_users)
    out = build(socks, pids, procs, users, containers, ts, load_user())
    out.update(host=host, docker={"available": docker_error is None, "error": docker_error},
               tailscale={"host_socket": ts["host_socket"], "errors": ts["errors"], "sidecars": config.TAILSCALE_SIDECARS},
               funnel_ports=list(FUNNEL_PORTS), ptrace=has_ptrace(), ts=int(time.time()))
    return out

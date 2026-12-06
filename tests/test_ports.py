"""Sezione Porte: socket dell'host, container, Tailscale Serve/Funnel e dati inseriti dall'utente."""
import os
import sys
from types import SimpleNamespace

import pytest

from app import db, docker_api, ports
from tests.test_api import authed, client  # noqa: F401  (fixture)

little = pytest.mark.skipif(sys.byteorder != "little", reason="indirizzi di /proc/net scritti per una CPU little-endian")
HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def _line(local, remote, st, uid, inode):
    return f"   0: {local} {remote} {st} 00000000:00000000 00:00000000 00000000 {uid:>5}        0 {inode} 1 0 100 0 0 10 0\n"


# ---------------------------------------------------------------- /proc/net e /proc/<pid>
@little
def test_scan_sockets_reads_listening_tcp_and_open_udp(tmp_path):
    net = tmp_path / "net"
    net.mkdir()
    (net / "tcp").write_text(HEAD
                             + _line("0100007F:1F90", "00000000:0000", "0A", 1000, 101)    # 127.0.0.1:8080 in ascolto
                             + _line("00000000:0016", "00000000:0000", "0A", 0, 102)       # 0.0.0.0:22
                             + _line("67666564:2328", "00000000:0000", "0A", 0, 103)       # 100.101.102.103:9000
                             + _line("0100007F:9C40", "0100007F:1F90", "01", 1000, 104))   # collegamento: no
    (net / "tcp6").write_text(HEAD
                              + _line("00000000000000000000000000000000:0050", "00000000000000000000000000000000:0000", "0A", 0, 201)
                              + _line("0000000000000000FFFF00001401A8C0:01BB", "00000000000000000000000000000000:0000", "0A", 0, 202))
    (net / "udp").write_text(HEAD
                             + _line("00000000:0035", "00000000:0000", "07", 0, 301)       # 0.0.0.0:53
                             + _line("00000000:A000", "08080808:0035", "01", 0, 302))      # client DNS: no
    got = {(s["proto"], s["ip"], s["port"]): (s["uid"], s["inode"]) for s in ports.scan_sockets(str(tmp_path))}
    assert got == {("tcp", "127.0.0.1", 8080): (1000, 101), ("tcp", "0.0.0.0", 22): (0, 102),
                   ("tcp", "100.101.102.103", 9000): (0, 103), ("tcp", "::", 80): (0, 201),
                   ("tcp", "192.168.1.20", 443): (0, 202), ("udp", "0.0.0.0", 53): (0, 301)}
    assert ports.scan_sockets(str(tmp_path / "manca")) == []


def test_parse_cgroup_finds_container_or_systemd_unit():
    cid = "a" * 64
    assert ports.parse_cgroup(f"0::/system.slice/docker-{cid}.scope\n") == {"container_id": cid}
    assert ports.parse_cgroup(f"12:pids:/docker/{cid}\n11:cpu:/docker/{cid}\n") == {"container_id": cid}
    assert ports.parse_cgroup("0::/system.slice/myapp.service\n") == {"unit": "myapp"}
    assert ports.parse_cgroup("0::/../../system.slice/nginx.service\n") == {"unit": "nginx"}     # cgroup namespace privato
    assert ports.parse_cgroup("0::/user.slice/user-1000.slice/user@1000.service/app.slice/web.service\n") == {"unit": "web"}
    assert ports.parse_cgroup("0::/user.slice/user-1000.slice/session-3.scope\n") == {}
    assert ports.parse_cgroup("") == {}


def test_proc_info_reads_name_command_and_cgroup(tmp_path):
    d = tmp_path / "42"
    d.mkdir()
    (d / "comm").write_text("python3\n")
    (d / "cmdline").write_bytes(b"python3\0/srv/app/main.py\0--port\x008000\0")
    (d / "cgroup").write_text("0::/system.slice/fotoapp.service\n")
    assert ports.proc_info(42, str(tmp_path)) == {"pid": 42, "process": "python3", "cmd": "python3 /srv/app/main.py --port 8000",
                                                  "unit": "fotoapp"}
    assert ports.proc_info(7, str(tmp_path)) == {"pid": 7}                       # processo sparito: niente errori


@pytest.mark.skipif(sys.platform == "win32", reason="servono i collegamenti simbolici di Linux")
def test_socket_owners_maps_inodes_to_pids(tmp_path):
    for pid, links in ((10, ["socket:[101]", "/dev/null"]), (20, ["socket:[202]", "socket:[999]"]), (30, [])):
        fd = tmp_path / str(pid) / "fd"
        fd.mkdir(parents=True)
        for i, target in enumerate(links):
            os.symlink(target, fd / str(i))
    (tmp_path / "net").mkdir()
    assert ports.socket_owners({101, 202, 303}, str(tmp_path)) == {101: 10, 202: 20}
    assert ports.socket_owners(set(), str(tmp_path)) == {}


# ---------------------------------------------------------------- Tailscale
NODE = {"id": "host", "dns": "pi.tail1234.ts.net", "tailnet": "tail1234.ts.net", "project": None}
SERVE = {
    "TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}, "80": {"HTTP": True},
            "5432": {"TCPForward": "127.0.0.1:5432"}, "993": {"TCPForward": "192.168.1.50:993", "TerminateTLS": "pi.tail1234.ts.net"}},
    "Web": {
        "pi.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}, "/foto": {"Proxy": "localhost:2283"},
                                                "/file": {"Path": "/srv/condivisi"}}},
        "pi.tail1234.ts.net:8443": {"Handlers": {"/": {"Text": "ciao"}}},
        "pi.tail1234.ts.net:80": {"Handlers": {"/": {"Proxy": "3000"}}},
    },
    "AllowFunnel": {"pi.tail1234.ts.net:8443": True},
    "Foreground": {"sessione": {"TCP": {"10000": {"HTTPS": True}},
                                "Web": {"pi.tail1234.ts.net:10000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9999"}}}}}},
    "Services": {"svc:git": {"TCP": {"22": {"TCPForward": "127.0.0.1:2222"}}}},
}


def test_parse_serve_lists_every_served_address():
    got = {s["url"]: s for s in ports.parse_serve(SERVE, NODE, {"192.168.1.20"})}
    assert set(got) == {"https://pi.tail1234.ts.net", "https://pi.tail1234.ts.net/foto", "https://pi.tail1234.ts.net/file",
                        "https://pi.tail1234.ts.net:8443", "http://pi.tail1234.ts.net", "tcp://pi.tail1234.ts.net:5432",
                        "tls://pi.tail1234.ts.net:993", "https://pi.tail1234.ts.net:10000", "tcp://git.tail1234.ts.net:22"}
    root = got["https://pi.tail1234.ts.net"]
    assert (root["kind"], root["port"], root["local_port"], root["funnel"], root["key"]) == \
        ("proxy", 443, 8080, False, "ts:https://pi.tail1234.ts.net")
    assert got["https://pi.tail1234.ts.net/foto"]["local_port"] == 2283
    assert got["https://pi.tail1234.ts.net/file"]["kind"] == "path" and got["https://pi.tail1234.ts.net/file"]["local_port"] is None
    assert got["https://pi.tail1234.ts.net:8443"]["funnel"] and got["https://pi.tail1234.ts.net:8443"]["kind"] == "text"
    assert got["http://pi.tail1234.ts.net"]["local_port"] == 3000                    # "3000" vuol dire 127.0.0.1:3000
    assert got["tcp://pi.tail1234.ts.net:5432"]["local_port"] == 5432
    assert got["tls://pi.tail1234.ts.net:993"]["local_port"] is None                 # un altro dispositivo della LAN
    assert got["https://pi.tail1234.ts.net:10000"]["foreground"]
    assert got["tcp://git.tail1234.ts.net:22"]["service"] == "svc:git"
    # configurazione di un container con la sua rete: le destinazioni non sono porte del Pi
    assert all(s["local_port"] is None for s in ports.parse_serve(SERVE, NODE, None))
    assert ports.parse_serve(None, NODE) == [] and ports.parse_serve({}, NODE) == []


def test_proxy_target():
    assert ports.proxy_target("http://127.0.0.1:8080") == ("127.0.0.1", 8080)
    assert ports.proxy_target("https+insecure://localhost:8443") == ("localhost", 8443)
    assert ports.proxy_target("http://localhost") == ("localhost", 80)
    assert ports.proxy_target("localhost:3000") == ("localhost", 3000)
    assert ports.proxy_target("3000") == ("127.0.0.1", 3000)
    assert ports.proxy_target("http://[::1]:8080") == ("::1", 8080)
    assert ports.proxy_target("http://x:99999") == (None, None)


def test_tailscale_scan_reads_host_and_sidecars(monkeypatch):
    status = {"BackendState": "Running", "MagicDNSSuffix": "tail1234.ts.net",
              "Self": {"DNSName": "pi.tail1234.ts.net.", "HostName": "pi", "TailscaleIPs": ["100.101.102.103"], "Online": True}}
    calls = []

    def localapi(sock, path, timeout=4.0):
        calls.append(path)
        return status if "/status" in path else {"TCP": {"443": {"HTTPS": True}},
                                                  "Web": {"pi.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8080"}}}}}

    sidecar_status = {"BackendState": "Running", "Self": {"DNSName": "foto.tail1234.ts.net.", "HostName": "foto", "Online": True,
                                                          "TailscaleIPs": ["100.90.1.2"]}}
    sidecar_serve = {"TCP": {"443": {"HTTPS": True}},
                     "Web": {"foto.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:2283"}}}},
                     "AllowFunnel": {"foto.tail1234.ts.net:443": True}}

    def exec_json(name, cmd):
        assert cmd[:3] == ["tailscale", "--socket", "/tmp/tailscaled.sock"]
        if name == "rotto":
            raise RuntimeError("no")
        if name == "doppione":                 # un container che fa girare il tailscaled del Pi stesso
            return status if "status" == cmd[3] else {}
        return sidecar_status if cmd[3] == "status" else sidecar_serve

    monkeypatch.setattr(ports, "find_socket", lambda: "/run/tailscale/tailscaled.sock")
    monkeypatch.setattr(ports, "localapi", localapi)
    monkeypatch.setattr(docker_api, "exec_json", exec_json)
    ctr = lambda name, **kw: {"id": name * 3, "name": name, "status": "running", "tailscale": True, "ts_socket": "/tmp/tailscaled.sock",
                              "project": "foto" if name == "ts-foto" else None, "network_mode": "bridge", **kw}
    containers = [ctr("ts-foto"), ctr("rotto"), ctr("doppione"), ctr("spento", status="exited"),
                  {"id": "app", "name": "foto-server", "status": "running", "network_mode": "container:" + "ts-foto" * 3}]
    r = ports.tailscale_scan(containers, {"lan": ["192.168.1.20"], "tailscale_ip": "100.101.102.103"})
    assert calls == ["/localapi/v0/status?peers=false", "/localapi/v0/serve-config"]
    nodes = {n["id"]: n for n in r["nodes"]}
    assert set(nodes) == {"host", "ctr:ts-foto", "ctr:rotto"}
    assert nodes["host"]["dns"] == "pi.tail1234.ts.net" and nodes["host"]["ports"] == [443]
    assert nodes["ctr:ts-foto"]["members"] == ["foto-server"] and nodes["ctr:ts-foto"]["project"] == "foto"
    assert nodes["ctr:rotto"]["error"]
    by_url = {s["url"]: s for s in r["serves"]}
    assert by_url["https://pi.tail1234.ts.net"]["local_port"] == 8080
    assert by_url["https://foto.tail1234.ts.net"]["funnel"] and by_url["https://foto.tail1234.ts.net"]["local_port"] is None
    assert r["host_socket"] and r["errors"] == []


def test_tailscale_scan_without_tailscale(monkeypatch):
    monkeypatch.setattr(ports, "find_socket", lambda: None)
    assert ports.tailscale_scan([], {}) == {"nodes": [], "serves": [], "host_socket": False, "errors": []}

    def broken(sock, path, timeout=4.0):
        raise OSError("connessione rifiutata")
    monkeypatch.setattr(ports, "find_socket", lambda: "/x.sock")
    monkeypatch.setattr(ports, "localapi", broken)
    r = ports.tailscale_scan([], {})
    assert r["nodes"] == [] and r["errors"] and "connessione" not in r["errors"][0]   # niente dettagli interni


# ---------------------------------------------------------------- unione dei dati
CID = {n: (n[:1] * 64) for n in ("homeassistant", "zigbee")}


def _ctr(name, status="running", binds=(), mode="bridge", project=None, exposed=(), cid=None):
    return {"id": cid or name.ljust(64, "0"), "name": name, "status": status, "project": project, "network_mode": mode,
            "bindings": [{"host_ip": ip, "host_port": hp, "container_port": cp, "proto": pr} for ip, hp, cp, pr in binds],
            "exposed": [{"port": p, "proto": "tcp"} for p in exposed], "is_self": False}


def _sock(proto, ip, port, inode, uid=0):
    return {"proto": proto, "ip": ip, "port": port, "uid": uid, "inode": inode}


def test_build_merges_sockets_containers_tailscale_and_user_data():
    sockets = [
        _sock("tcp", "0.0.0.0", 2283, 1), _sock("tcp", "::", 2283, 2),               # docker-proxy di immich
        _sock("tcp", "0.0.0.0", 8123, 3),                                              # home assistant (rete host)
        _sock("tcp", "127.0.0.1", 5000, 4),                                            # servizio systemd
        _sock("tcp", "0.0.0.0", 22, 5),                                                # sshd, processo non leggibile
        _sock("tcp", "100.101.102.103", 9000, 6, uid=1000),                            # script lanciato a mano
        _sock("udp", "0.0.0.0", 45000, 7),                                             # porta UDP di passaggio
        _sock("tcp", "0.0.0.0", 7777, 8, uid=1000),                                    # chissà
        _sock("tcp", "0.0.0.0", 8080, 9),                                              # zigbee2mqtt, processo non leggibile
        _sock("tcp", "0.0.0.0", 8888, 10),                                             # "nuovo" (rete host), non leggibile
        _sock("tcp", "0.0.0.0", 8444, 11, uid=1000),                                   # qualcuno, mentre "fermo" aspetta
        _sock("tcp", "0.0.0.0", 4444, 0),                                              # socket del kernel: nessun processo
    ]
    pids = {1: 100, 2: 100, 3: 300, 4: 400, 6: 600}
    procs = {100: {"pid": 100, "process": "docker-proxy", "unit": "docker"},
             300: {"pid": 300, "process": "python3", "container_id": CID["homeassistant"]},
             400: {"pid": 400, "process": "gunicorn", "unit": "fotoapp", "cmd": "gunicorn app:app"},
             600: {"pid": 600, "process": "python3", "cmd": "python3 bot.py"}}
    containers = [
        _ctr("immich_server", binds=[("0.0.0.0", 2283, 2283, "tcp")], project="immich"),
        _ctr("homeassistant", mode="host", cid=CID["homeassistant"]),
        _ctr("vecchio_ha", status="exited", binds=[("", 8123, 8123, "tcp")]),
        _ctr("prova_a", status="exited", binds=[("", 9999, 80, "tcp")]),
        _ctr("prova_b", status="created", binds=[("", 9999, 80, "tcp")]),
        _ctr("pihole", binds=[("0.0.0.0", 53, 53, "udp")]),
        _ctr("zigbee", mode="host", exposed=[8080], cid=CID["zigbee"]),
        _ctr("vecchio", status="exited", binds=[("", 8888, 80, "tcp")]),
        _ctr("nuovo", mode="host", exposed=[8888]),
        _ctr("fermo", status="exited", binds=[("", 8444, 443, "tcp")]),
    ]
    node = {"id": "host", "dns": "pi.tail1234.ts.net", "tailnet": "tail1234.ts.net", "project": None}
    cfg = {"TCP": {"443": {"HTTPS": True}, "8443": {"HTTPS": True}},
           "Web": {"pi.tail1234.ts.net:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:2283"}}},
                   "pi.tail1234.ts.net:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:6000"}}}}}
    ts = {"nodes": [node], "serves": ports.parse_serve(cfg, node, set())}
    user = {"port:tcp/7000": {"project": "Futuro", "manual": True, "note": "per il nuovo sito"},
            "port:tcp/5000": {"project": "Altro", "manual": True},
            "port:tcp/2283": {"project": "Foto"},
            "port:tcp/9000": {"hidden": True},
            "ts:https://nas.tail1234.ts.net": {"project": "NAS", "manual": True, "target": "Synology", "funnel": True}}
    r = ports.build(sockets, pids, procs, {0: "root", 1000: "pi"}, containers, ts, user)
    p = {(x["proto"], x["port"]): x for x in r["ports"]}

    assert ("udp", 45000) not in p                                                       # rumore UDP scartato
    assert [x["port"] for x in r["ports"]] == sorted(x["port"] for x in r["ports"])

    immich = p[("tcp", 2283)]
    assert [o["name"] for o in immich["owners"]] == ["immich_server"]                    # docker-proxy non conta
    assert (immich["project"], immich["auto_project"], immich["scope"], immich["state"]) == ("Foto", "immich", ["all"], "active")
    assert immich["serves"] == ["ts:https://pi.tail1234.ts.net"] and immich["warnings"] == []

    ha = p[("tcp", 8123)]
    assert {o["name"] for o in ha["owners"]} == {"homeassistant", "vecchio_ha"}
    assert ha["project"] == "homeassistant"
    assert any("vecchio_ha" in w and "non potrà ripartire" in w for w in ha["warnings"])

    svc = p[("tcp", 5000)]
    assert svc["owners"][0]["kind"] == "service" and svc["auto_project"] == "fotoapp" and svc["scope"] == ["local"]
    assert any("Riservata a «Altro» ma in uso da «fotoapp»" in w for w in svc["warnings"])

    ssh = p[("tcp", 22)]
    assert ssh["system"] and ssh["project"] == "Sistema" and ssh["owners"][0]["name"] == "SSH"

    bot = p[("tcp", 9000)]
    assert bot["scope"] == ["tailscale"] and bot["owners"][0]["kind"] == "process" and bot["owners"][0]["user"] == "pi"
    assert bot["hidden"]

    assert p[("tcp", 7777)]["owners"][0]["name"] == "Processo di pi"
    assert r["unknown_owners"] == 2                                                      # 7777 e 8444, non il kernel
    assert p[("tcp", 4444)]["owners"][0]["name"] == "Kernel" and p[("tcp", 4444)]["system"]
    assert [o["name"] for o in p[("tcp", 8080)]["owners"]] == ["zigbee"]                 # dedotto dalla porta dichiarata
    # un container fermo non "possiede" la porta che qualcun altro usa adesso
    swap = p[("tcp", 8888)]
    assert [o["name"] for o in swap["owners"]] == ["nuovo", "vecchio"] and swap["project"] == "nuovo"
    assert any("«vecchio» è fermo" in w and "«nuovo»" in w for w in swap["warnings"])
    busy = p[("tcp", 8444)]
    assert busy["project"] is None and [o["kind"] for o in busy["owners"]] == ["unknown", "container"]
    assert any("«fermo» è fermo" in w and "Processo di pi" in w for w in busy["warnings"])
    assert p[("udp", 53)]["project"] == "pihole"

    stopped = p[("tcp", 9999)]
    assert stopped["state"] == "stopped" and any("più container fermi" in w for w in stopped["warnings"])

    future = p[("tcp", 7000)]
    assert (future["state"], future["project"], future["owners"], future["note"]) == ("reserved", "Futuro", [], "per il nuovo sito")

    s = {x["url"]: x for x in r["serves"]}
    assert s["https://pi.tail1234.ts.net"]["project"] == "Foto"
    assert s["https://pi.tail1234.ts.net:8443"]["warnings"] == ["Nessun servizio in ascolto sulla porta 6000 del Raspberry"]
    nas = s["https://nas.tail1234.ts.net"]
    assert nas["manual"] and nas["funnel"] and nas["project"] == "NAS" and nas["port"] == 443 and nas["target"] == "Synology"


def test_has_ptrace_reads_effective_capabilities(tmp_path):
    (tmp_path / "self").mkdir()
    status = tmp_path / "self" / "status"
    status.write_text("Name:\tpython\nCapEff:\t00000000a80425fb\n")                   # predefiniti di Docker
    assert ports.has_ptrace(str(tmp_path)) is False
    status.write_text("Name:\tpython\nCapEff:\t00000000a80c25fb\n")                   # + SYS_PTRACE (bit 19)
    assert ports.has_ptrace(str(tmp_path)) is True
    assert ports.has_ptrace(str(tmp_path / "nessuno")) is None


def test_scope():
    assert ports.scope(["0.0.0.0"]) == ["all"] and ports.scope(["::", "127.0.0.1"]) == ["all"]
    assert ports.scope(["127.0.0.1", "::1"]) == ["local"]
    assert ports.scope(["100.101.102.103"]) == ["tailscale"]
    assert ports.scope(["192.168.1.20", "100.101.102.103"]) == ["lan", "tailscale"]
    assert ports.scope([""]) == ["all"]                    # porta pubblicata da Docker senza indirizzo


# ---------------------------------------------------------------- dati dell'utente
def test_user_records_are_validated(fresh_db):
    assert ports.save_user({"key": "port:tcp/08080", "project": " Foto ", "manual": True}) == "port:tcp/8080"
    assert ports.load_user() == {"port:tcp/8080": {"project": "Foto", "manual": True}}
    for bad in ({"key": "port:tcp/70000", "project": "x"}, {"key": "port:sctp/80"}, {"key": "porta 80"},
                {"key": "port:tcp/80", "url": "javascript:alert(1)"}, {"key": "port:tcp/80", "url": "http://x\" onmouseover=1"},
                {"key": "port:tcp/80", "manual": True}, {"key": "ts:javascript:alert(1)"}, {"key": "ts:"},
                {"key": "port:tcp/80", "project": "x" * 61}, {"key": "port:tcp/80", "note": "n" * 301}):
        with pytest.raises(ValueError):
            ports.save_user(bad)
    assert ports.save_user({"key": "ts:tcp://pi.tail1234.ts.net:5432", "project": "DB", "target": "postgres"}).startswith("ts:tcp://")
    assert ports.save_user({"key": "port:tcp/8080", "project": "", "note": ""}) == "port:tcp/8080"   # vuoto = dimentica
    assert "port:tcp/8080" not in ports.load_user()
    assert ports.delete_user("ts:tcp://pi.tail1234.ts.net:5432") and not ports.delete_user("ts:tcp://pi.tail1234.ts.net:5432")
    assert not ports.delete_user("niente")


def test_user_records_limit(fresh_db, monkeypatch):
    monkeypatch.setattr(ports, "MAX_USER", 2)
    ports.save_user({"key": "port:tcp/1", "project": "a"})
    ports.save_user({"key": "port:tcp/2", "project": "b"})
    ports.save_user({"key": "port:tcp/2", "project": "c"})          # modificare una voce esistente si può sempre
    with pytest.raises(ValueError):
        ports.save_user({"key": "port:tcp/3", "project": "d"})


# ---------------------------------------------------------------- Docker reale (client simulato)
def test_docker_port_bindings_running_stopped_and_host(monkeypatch):
    def ctr(name, status, attrs, labels=None):
        return SimpleNamespace(name=name, id=name * 2, status=status, labels=labels or {}, attrs=attrs)
    cs = [
        ctr("web", "running", {"NetworkSettings": {"Ports": {"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"},
                                                                         {"HostIp": "::", "HostPort": "8080"}], "443/tcp": None}},
                               "HostConfig": {"NetworkMode": "bridge"}, "Config": {"Image": "nginx:1"}},
            {"com.docker.compose.project": "sito"}),
        ctr("db", "exited", {"NetworkSettings": {"Ports": {}},
                             "HostConfig": {"NetworkMode": "bridge", "PortBindings": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}],
                                                                                    "9000/tcp": [{"HostIp": "", "HostPort": ""}]}},
                             "Config": {"Image": "postgres:16"}}),
        ctr("ts", "running", {"NetworkSettings": {}, "HostConfig": {"NetworkMode": "host"},
                              "Config": {"Image": "ghcr.io/tailscale/tailscale:v1.80", "ExposedPorts": {"41641/udp": {}},
                                         "Env": ["TS_AUTHKEY=segreto", "TS_SOCKET=/var/run/tailscale/tailscaled.sock"]}}),
    ]
    monkeypatch.setattr(docker_api, "client", lambda: SimpleNamespace(containers=SimpleNamespace(list=lambda all: cs)))
    monkeypatch.setattr(docker_api, "_is_self", lambda c: False)
    got = {c["name"]: c for c in docker_api.port_bindings()}
    assert got["web"]["bindings"] == [{"host_ip": "0.0.0.0", "host_port": 8080, "container_port": 80, "proto": "tcp"},
                                      {"host_ip": "::", "host_port": 8080, "container_port": 80, "proto": "tcp"}]
    assert got["web"]["project"] == "sito" and not got["web"]["tailscale"]
    assert got["db"]["bindings"] == [{"host_ip": "127.0.0.1", "host_port": 5432, "container_port": 5432, "proto": "tcp"}]
    assert got["ts"]["tailscale"] and got["ts"]["exposed"] == [{"port": 41641, "proto": "udp"}]
    assert got["ts"]["ts_socket"] == "/var/run/tailscale/tailscaled.sock"
    assert "segreto" not in repr(got)                                       # i valori delle variabili non escono
    assert docker_api._is_tailscale_image("tailscale/tailscale@sha256:abc") and not docker_api._is_tailscale_image("nginx")


# ---------------------------------------------------------------- API
@pytest.fixture()
def fake_host(monkeypatch):
    socks = [_sock("tcp", "0.0.0.0", 8080, 1), _sock("tcp", "0.0.0.0", 22, 2)]
    monkeypatch.setattr(ports, "scan_sockets", lambda proc=None: socks)
    monkeypatch.setattr(ports, "socket_owners", lambda inodes, proc=None: {})
    monkeypatch.setattr(ports, "find_socket", lambda: None)
    ports._cache.clear()
    yield
    ports._cache.clear()


def test_ports_api(authed, fake_host):
    d = authed.get("/api/ports").json()
    for k in ("ports", "serves", "nodes", "host", "docker", "tailscale", "funnel_ports", "unknown_owners"):
        assert k in d, k
    p = {(x["proto"], x["port"]): x for x in d["ports"]}
    assert p[("tcp", 53)]["project"] == "pihole" and p[("tcp", 80)]["state"] == "active"      # dal Docker simulato
    assert [o["name"] for o in p[("tcp", 8080)]["owners"]] == ["pi-dashboard"]                # rete host, porta dichiarata
    assert p[("tcp", 22)]["system"] and d["tailscale"]["host_socket"] is False

    r = authed.put("/api/ports/user", json={"key": "port:tcp/8080", "project": "Dashboard", "note": "questa"})
    assert r.status_code == 200 and r.json()["key"] == "port:tcp/8080"
    p = {x["key"]: x for x in authed.get("/api/ports").json()["ports"]}
    assert p["port:tcp/8080"]["project"] == "Dashboard" and p["port:tcp/8080"]["note"] == "questa"
    assert authed.put("/api/ports/user", json={"key": "port:tcp/7000", "project": "Nuovo", "manual": True}).status_code == 200
    assert {x["key"]: x for x in authed.get("/api/ports").json()["ports"]}["port:tcp/7000"]["state"] == "reserved"
    bad = authed.put("/api/ports/user", json={"key": "port:tcp/7000", "url": "javascript:alert(1)"})
    assert bad.status_code == 400 and "http" in bad.json()["detail"]
    assert authed.delete("/api/ports/user", params={"key": "port:tcp/7000"}).status_code == 200
    assert authed.delete("/api/ports/user", params={"key": "port:tcp/7000"}).status_code == 404
    assert "port:tcp/7000" not in {x["key"] for x in authed.get("/api/ports?refresh=1").json()["ports"]}
    db.set_setting(ports.USER_KEY, {})


def test_ports_api_requires_login_and_csrf_header(client):
    assert client.get("/api/ports").status_code == 401
    client.post("/api/login", json={"password": "segreta"})
    assert client.put("/api/ports/user", json={"key": "port:tcp/1", "project": "x"}).status_code == 403
    assert client.delete("/api/ports/user", params={"key": "port:tcp/1"}).status_code == 403

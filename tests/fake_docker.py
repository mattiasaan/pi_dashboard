"""Docker simulato per i test e per l'anteprima UI."""
from app import docker_api

STATE = {
    "containers": [
        {"id": "a1b2c3d4e5f6", "name": "pihole", "image": "pihole/pihole:latest", "status": "running", "health": "healthy",
         "state_text": "running", "exit_code": 0, "started_at": "x", "restart_policy": "unless-stopped",
         "ports": ["53→53/tcp", "80→80/tcp"], "cpu": 1.4, "mem_used": 96_000_000, "mem_limit": 8_000_000_000, "is_self": False,
         "project": None, "service": None, "finished_at": None, "oom_killed": False},
        {"id": "b2c3d4e5f6a1", "name": "home-assistant", "image": "ghcr.io/home-assistant/home-assistant:stable", "status": "running", "health": None,
         "state_text": "running", "exit_code": 0, "started_at": "x", "restart_policy": "always",
         "ports": [], "cpu": 6.2, "mem_used": 412_000_000, "mem_limit": 8_000_000_000, "is_self": False,
         "project": None, "service": None, "finished_at": None, "oom_killed": False},
        {"id": "c3d4e5f6a1b2", "name": "pi-dashboard", "image": "pi-dashboard:latest", "status": "running", "health": "healthy",
         "state_text": "running", "exit_code": 0, "started_at": "x", "restart_policy": "unless-stopped",
         "ports": [], "cpu": 0.8, "mem_used": 61_000_000, "mem_limit": 8_000_000_000, "is_self": True,
         "project": "pi-dashboard", "service": "pi-dashboard", "finished_at": None, "oom_killed": False},
        {"id": "d4e5f6a1b2c3", "name": "nextcloud", "image": "nextcloud:29", "status": "exited", "health": None,
         "state_text": "exited", "exit_code": 137, "started_at": "x", "restart_policy": "no",
         "ports": [], "cpu": None, "mem_used": None, "mem_limit": None, "is_self": False,
         "project": "immich", "service": "immich-server", "finished_at": "2026-10-26T10:00:00Z", "oom_killed": True},
        {"id": "e5f6a1b2c3d4", "name": "immich_postgres", "image": "tensorchord/pgvecto-rs:pg14", "status": "running", "health": "healthy",
         "state_text": "running", "exit_code": 0, "started_at": "x", "restart_policy": "always",
         "ports": [], "cpu": 3.1, "mem_used": 220_000_000, "mem_limit": 8_000_000_000, "is_self": False,
         "project": "immich", "service": "database", "finished_at": None, "oom_killed": False},
        {"id": "f6a1b2c3d4e5", "name": "immich_redis", "image": "redis:7", "status": "exited", "health": None,
         "state_text": "exited", "exit_code": 0, "started_at": "x", "restart_policy": "always",
         "ports": [], "cpu": None, "mem_used": None, "mem_limit": None, "is_self": False,
         "project": "immich", "service": "redis", "finished_at": "2026-10-26T09:00:00Z", "oom_killed": False},
    ],
    "calls": [],
}


import copy
_INITIAL = copy.deepcopy(STATE["containers"])


SCAN_OUTPUT = """##APT
libssl3/stable-security 3.0.15-1~deb12u1 arm64 [upgradable from: 3.0.14-1~deb12u2]
raspi-firmware/stable 1:1.20241126-1 all [upgradable from: 1:1.20241008-1]
##GIT immich
branch main
local 1111111111111111111111111111111111111111
remote 2222222222222222222222222222222222222222
##GIT pi-dashboard
branch main
local 3333333333333333333333333333333333333333
remote 3333333333333333333333333333333333333333
known
##END"""
UPDATE_OUTPUT = """Cartella: /home/pi/immich

▶ git pull
Updating 1111111..2222222
Fast-forward
 docker-compose.yml | 2 +-
 1 file changed, 1 insertion(+), 1 deletion(-)

▶ docker compose pull
 redis Pulled
 database Pulled

▶ docker compose up -d --build
 Container immich_redis  Recreated
 Container immich_postgres  Started

✔ Aggiornamento completato"""


def reset():
    STATE["containers"][:] = copy.deepcopy(_INITIAL)
    STATE["calls"].clear()
    STATE["jobs"] = []
    STATE["registry"] = {"redis:7": "bbb", "pihole/pihole:latest": "aaa", "tensorchord/pgvecto-rs:pg14": "aaa",
                         "nextcloud:29": "aaa"}                   # redis: c'è una versione nuova
    STATE["local_digest"] = {}
    STATE["job_output"] = {"scan": (SCAN_OUTPUT, 0, 0), "update": (UPDATE_OUTPUT, 0, 0)}


def install(monkeypatch=None):
    reset()
    def list_containers(with_stats=True):
        return [dict(c) for c in STATE["containers"]]

    def action(name, act):
        c = next((c for c in STATE["containers"] if c["name"] == name), None)
        if not c:
            raise LookupError("Container non trovato")
        if c["is_self"] and act != "start":
            raise PermissionError("Non posso fermare la dashboard da sé stessa")
        if act == "remove":
            if c["status"] == "running":
                raise ValueError("Ferma il container prima di rimuoverlo")
            STATE["calls"].append((name, act))
            STATE["containers"].remove(c)
            return name
        STATE["calls"].append((name, act))
        c["status"] = "running" if act in ("start", "restart") else "exited"
        c["exit_code"] = 0
        c["cpu"] = 0.5 if c["status"] == "running" else None
        return name

    def logs(name, tail=200):
        if not any(c["name"] == name for c in STATE["containers"]):
            raise LookupError("Container non trovato")
        return "\n".join(f"2026-10-24T13:00:{i:02d}Z riga di log {i} <b>html</b>" for i in range(min(tail, 30)))

    def reboot_host(a):
        STATE["calls"].append(("host", a))

    def details(name):
        c = next((c for c in STATE["containers"] if c["name"] == name), None)
        if not c:
            raise LookupError("Container non trovato")
        return {"name": name, "id": c["id"], "image": c["image"], "created": "2026-09-01T10:00:00Z", "started_at": "2026-10-20T08:00:00Z",
                "finished_at": c["finished_at"], "status": c["status"], "exit_code": c["exit_code"], "oom_killed": c["oom_killed"],
                "error": None, "restart_count": 2, "restart_policy": c["restart_policy"], "command": "/init", "user": "root",
                "workdir": "/app", "network_mode": "bridge", "networks": [{"name": "bridge", "ip": "172.17.0.2"}],
                "mounts": [{"source": "/srv/data", "target": "/data", "rw": True, "type": "bind"}],
                "env_names": ["TZ", "DB_PASSWORD"], "project": c["project"], "memory_limit": None}

    def usage():
        return {"images": {"count": 9, "size": 4_200_000_000, "unused_size": 900_000_000, "unused_count": 3, "dangling_count": 2, "dangling_size": 300_000_000},
                "containers": {"count": 6, "size": 50_000_000}, "volumes": {"count": 4, "size": 1_800_000_000},
                "build_cache": {"count": 7, "size": 600_000_000, "reclaimable": 450_000_000}}

    def prune(what):
        if what not in ("images", "build_cache"):
            raise ValueError("Operazione non valida")
        STATE["calls"].append(("prune", what))
        return {"reclaimed": 300_000_000, "removed": 2}

    def port_bindings():
        out = []
        for c in STATE["containers"]:
            binds = []
            for p in c["ports"]:                      # "8080→80/tcp" oppure "127.0.0.1:8080→80/tcp"
                host, _, cport = p.partition("→")
                ip, _, hp = host.rpartition(":")
                num, _, proto = cport.partition("/")
                binds.append({"host_ip": ip or "0.0.0.0", "host_port": int(hp), "container_port": int(num), "proto": proto})
            out.append({"id": c["id"] * 5 + "abcd", "name": c["name"], "status": c["status"], "image": c["image"],
                        "project": c["project"], "service": c["service"], "network_mode": "host" if c["is_self"] else "bridge",
                        "bindings": binds, "exposed": [{"port": 8080, "proto": "tcp"}] if c["is_self"] else [],
                        "is_self": c["is_self"], "tailscale": False, "ts_socket": "/tmp/tailscaled.sock"})
        return out

    def exec_json(name, cmd):
        STATE["calls"].append((name, "exec", " ".join(cmd)))
        raise RuntimeError("exec non disponibile nel Docker simulato")

    # ---- progetti Compose, registro e lavori sull'host (aggiornamenti)
    def compose_projects():
        out = {}
        for c in STATE["containers"]:
            p = c["project"] or ""
            wd = f"/home/pi/{p}" if p else ""
            d = out.setdefault(p, {"name": p, "working_dir": wd, "config_files": [f"{wd}/docker-compose.yml"] if p else [],
                                   "containers": [], "images": [], "has_self": False})
            d["containers"].append(c["name"])
            d["has_self"] = d["has_self"] or c["is_self"]
            local = c["image"].startswith("pi-dashboard")
            repo = c["image"].rsplit(":", 1)[0]
            d["images"].append({"container": c["name"], "service": c["service"], "ref": c["image"], "id": "sha256:" + c["id"],
                                "digests": [] if local else [f"{repo}@sha256:{STATE['local_digest'].get(c['image'], 'aaa')}"],
                                "created": None})
        return out

    def registry_digest(ref):
        if ref not in STATE["registry"]:
            raise RuntimeError("manifest unknown")
        return "sha256:" + STATE["registry"][ref]

    def run_host_job(kind, target, script, labels=None):
        import time as _t
        name = f"pidash-{kind}-{target}-{len(STATE['jobs'])}"
        out, code, secs = STATE["job_output"].get(kind, ("", 0, 0))
        STATE["jobs"].append({"name": name, "kind": kind, "target": target, "started": int(_t.time()), "t0": _t.time(),
                              "secs": secs, "exit_code": code, "log": out, "script": script,
                              "action": (labels or {}).get("pi-dashboard.action")})
        STATE["calls"].append(("job", kind, target))
        return name

    def _job_view(j):
        import time as _t
        running = _t.time() - j["t0"] < j["secs"]
        return {"name": j["name"], "kind": j["kind"], "target": j["target"], "action": j.get("action"),
                "started": j["started"], "running": running,
                "exit_code": None if running else j["exit_code"], "finished_at": None}

    def host_jobs(kind=None):
        return [_job_view(j) for j in STATE["jobs"] if not kind or j["kind"] == kind]

    def job_logs(name, tail=600):
        import time as _t
        j = next((j for j in STATE["jobs"] if j["name"] == name), None)
        if not j:
            raise LookupError("Lavoro non trovato")
        lines = j["log"].splitlines()
        if j["secs"]:                                 # in corso: il log cresce con il tempo, come quello vero
            lines = lines[:max(1, int(len(lines) * min(1, (_t.time() - j["t0"]) / j["secs"])))]
        return "\n".join(lines[-tail:])

    def run_image_job(kind, target, argv):
        return run_host_job(kind, target, " ".join(argv))

    def space_details():
        GB = 1024 ** 3
        ctrs = []
        for c in STATE["containers"]:
            vols = [f"{c['project']}_data"] if c["project"] == "immich" and c["service"] == "database" else []
            binds = ["/home/pi/immich/library"] if c["service"] == "immich-server" else ["/home/pi/pi-dashboard/data"] if c["is_self"] else []
            ctrs.append({"name": c["name"], "project": c["project"], "image": c["image"], "image_id": "sha256:" + c["id"],
                         "rw": int(0.02 * GB) if c["status"] == "running" else int(0.001 * GB), "volumes": vols, "binds": binds})
        vols = [{"name": "immich_data", "size": int(2.4 * GB), "used_by": ["immich_postgres"], "mountpoint": "/var/lib/docker/volumes/immich_data/_data"},
                {"name": "vecchio_db", "size": int(0.8 * GB), "used_by": [], "mountpoint": "/var/lib/docker/volumes/vecchio_db/_data"}]
        imgs = {"sha256:" + c["id"]: int(0.4 * GB) for c in STATE["containers"]}
        return {"containers": ctrs, "volumes": vols, "images": imgs, "build_cache": int(0.6 * GB)}

    def remove_job(name):
        STATE["jobs"][:] = [j for j in STATE["jobs"] if j["name"] != name]

    patches = dict(list_containers=list_containers, action=action, logs=logs, reboot_host=reboot_host,
                   details=details, usage=usage, prune=prune, port_bindings=port_bindings, exec_json=exec_json,
                   compose_projects=compose_projects, registry_digest=registry_digest, run_host_job=run_host_job,
                   host_jobs=host_jobs, job_logs=job_logs, remove_job=remove_job, run_image_job=run_image_job,
                   space_details=space_details)
    for k, v in patches.items():
        if monkeypatch:
            monkeypatch.setattr(docker_api, k, v)
        else:
            setattr(docker_api, k, v)

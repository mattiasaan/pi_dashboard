"""Gestione container Docker tramite /var/run/docker.sock."""
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config

try:
    import docker
    from docker.errors import APIError, DockerException, NotFound
except ImportError:  # pragma: no cover
    docker = None  # type: ignore

_client = None
_client_lock = threading.Lock()
_stats_cache: dict[str, tuple[float, dict]] = {}
_pool = ThreadPoolExecutor(max_workers=6)

SELF_ID = os.environ.get("HOSTNAME", "")  # nel container l'hostname è l'id breve (non con network host)
if not re.fullmatch(r"[0-9a-f]{12,64}", SELF_ID):
    SELF_ID = ""                          # con network host è il nome del Pi: confrontarlo con gli id sarebbe un errore
SELF_NAME = os.environ.get("SELF_CONTAINER_NAME", "pi-dashboard")


class DockerUnavailable(Exception):
    pass


def client():
    global _client
    if not config.DOCKER_ENABLED or docker is None:
        raise DockerUnavailable("Docker disabilitato")
    with _client_lock:
        if _client is None:
            try:
                _client = docker.from_env(timeout=8)
                _client.ping()
            except DockerException as e:
                _client = None
                raise DockerUnavailable(f"Docker non raggiungibile: {e}") from e
        return _client


def calc_cpu_percent(st: dict) -> float:
    """Formula ufficiale di docker stats."""
    try:
        cpu = st["cpu_stats"]; pre = st["precpu_stats"]
        dcpu = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"]["total_usage"]
        dsys = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
        ncpu = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
        if dsys > 0 and dcpu > 0:
            return round(dcpu / dsys * ncpu * 100, 1)
    except (KeyError, TypeError, ZeroDivisionError):
        pass
    return 0.0


def calc_mem(st: dict) -> tuple[int | None, int]:
    """(usata, limite) come docker stats: usage - cache inattiva. Usata è None se Docker non la fornisce
    (sul Raspberry succede quando il controller cgroup della memoria è spento: docker stats mostra 0B / 0B)."""
    try:
        m = st["memory_stats"]
        stats = m.get("stats", {})
        cache = stats.get("inactive_file", stats.get("total_inactive_file", stats.get("cache", 0)))
        return max(m["usage"] - cache, 0), m.get("limit", 0)
    except (KeyError, TypeError):
        return None, 0


PROC = "/proc"                                  # radice di procfs (cambia solo nei test)
PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_CONTAINER_ID = re.compile(r"[0-9a-f]{64}")
_proc_mem: tuple[float, dict] = (-1e9, {})


def proc_memory() -> dict[str, int]:
    """Memoria (RSS) dei processi di ogni container, per id completo: la stima usata quando Docker non dà la memoria.
    Con pid: host la dashboard vede i processi di tutti i container; la memoria condivisa conta più volte."""
    global _proc_mem
    now = time.monotonic()
    if now - _proc_mem[0] < 10:
        return _proc_mem[1]
    out: dict[str, int] = {}
    try:
        pids = [x for x in os.listdir(PROC) if x.isdigit()]
    except OSError:
        pids = []
    for pid in pids:
        try:
            with open(os.path.join(PROC, pid, "cgroup"), errors="replace") as f:
                m = _CONTAINER_ID.search(f.read())
            if not m:
                continue
            with open(os.path.join(PROC, pid, "statm")) as f:
                rss = int(f.read().split()[1]) * PAGE_SIZE
        except (OSError, ValueError, IndexError):
            continue
        out[m.group(0)] = out.get(m.group(0), 0) + rss
    _proc_mem = (now, out)
    return out


_prev_cpu: dict[str, tuple[float, int]] = {}   # id -> (istante, nanosecondi di CPU usati)
_one_shot = True                                # lo si disattiva da solo con un Docker molto vecchio


def _read_stats(c) -> dict:
    """Una lettura delle statistiche. Con one_shot Docker risponde subito invece di aspettare un secondo
    campione (circa 1-2 s per container): su un Pi 3 con molti container fa la differenza."""
    global _one_shot
    if _one_shot:
        try:
            return c.stats(stream=False, one_shot=True)
        except Exception as e:
            if e.__class__.__name__ != "InvalidVersion":
                raise
            _one_shot = False
    return c.stats(stream=False)


def _stats_for(c) -> dict:
    now = time.monotonic()
    hit = _stats_cache.get(c.id)
    if hit and now - hit[0] < 5:
        return hit[1]
    try:
        st = _read_stats(c)
        used, limit = calc_mem(st)
        cpu = calc_cpu_percent(st)              # daemon che includono già il campione precedente
        total = st["cpu_stats"]["cpu_usage"]["total_usage"]
        prev = _prev_cpu.get(c.id)
        _prev_cpu[c.id] = (now, total)
        if prev and now > prev[0] and total >= prev[1]:
            cpu = round((total - prev[1]) / ((now - prev[0]) * 1e9) * 100, 1)   # % di un core, come docker stats
        elif not cpu:
            cpu = None if not prev else 0.0     # prima lettura: ancora nessun dato
        out = {"cpu": cpu, "mem_used": used, "mem_limit": limit}
    except Exception:
        out = {"cpu": None, "mem_used": None, "mem_limit": None}
    _stats_cache[c.id] = (now, out)
    return out


def _ports(c) -> list[str]:
    out = []
    for cport, binds in (c.attrs.get("NetworkSettings", {}).get("Ports") or {}).items():
        for b in binds or []:
            # una porta legata solo al Pi stesso porta l'indirizzo davanti: dagli altri dispositivi non si apre
            local = "127.0.0.1:" if b.get("HostIp") in ("127.0.0.1", "::1") else ""
            out.append(f"{local}{b['HostPort']}→{cport}")
    return sorted(set(out))


def _is_self(c) -> bool:
    return c.name == SELF_NAME or (bool(SELF_ID) and c.id.startswith(SELF_ID))


def list_containers(with_stats: bool = True) -> list[dict]:
    cl = client()
    try:
        containers = cl.containers.list(all=True)
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    containers = [c for c in containers if not (c.labels or {}).get(JOB_LABEL)]   # i lavori della dashboard non sono progetti
    running = [c for c in containers if c.status == "running"]
    alive = {c.id for c in containers}          # niente memoria per i container ormai eliminati
    for cache in (_stats_cache, _prev_cpu):
        for gone in [k for k in cache if k not in alive]:
            cache.pop(gone, None)
    stats = {}
    if with_stats and running:
        for c, s in zip(running, _pool.map(_stats_for, running)):
            stats[c.id] = s
        if any(s.get("mem_used") is None for s in stats.values()):
            est = proc_memory()
            for cid, s in stats.items():
                if s.get("mem_used") is None and est.get(cid):
                    stats[cid] = {**s, "mem_used": est[cid], "mem_est": True}     # copia: la cache resta com'era
    out = []
    for c in containers:
        tags = c.image.tags if c.image else []
        health = (c.attrs.get("State", {}).get("Health") or {}).get("Status")
        s = stats.get(c.id, {})
        out.append({
            "id": c.short_id, "name": c.name, "image": tags[0] if tags else (c.attrs.get("Config", {}).get("Image") or "?"),
            "status": c.status, "health": health,
            "state_text": c.attrs.get("State", {}).get("Status"),
            "exit_code": c.attrs.get("State", {}).get("ExitCode"),
            "started_at": c.attrs.get("State", {}).get("StartedAt"),
            "restart_policy": (c.attrs.get("HostConfig", {}).get("RestartPolicy") or {}).get("Name") or "no",
            "ports": _ports(c), "cpu": s.get("cpu"), "mem_used": s.get("mem_used"),
            "mem_limit": s.get("mem_limit"), "mem_est": bool(s.get("mem_est")), "is_self": _is_self(c),
            "project": (c.labels or {}).get("com.docker.compose.project"),
            "service": (c.labels or {}).get("com.docker.compose.service"),
            "finished_at": c.attrs.get("State", {}).get("FinishedAt"),
            "oom_killed": bool(c.attrs.get("State", {}).get("OOMKilled")),
        })
    out.sort(key=lambda x: (x["status"] != "running", x["name"].lower()))
    return out


def _get(name: str):
    try:
        return client().containers.get(name)
    except NotFound as e:
        raise LookupError("Container non trovato") from e
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e


def action(name: str, act: str) -> str:
    c = _get(name)
    if _is_self(c) and act in ("stop", "restart", "kill", "remove"):
        raise PermissionError("Non posso modificare la dashboard da sé stessa: usa `docker compose` dall'host")
    try:
        if act == "start":
            c.start()
        elif act == "stop":
            c.stop(timeout=10)
        elif act == "restart":
            c.restart(timeout=10)
        elif act == "remove":
            # come `docker rm`: solo se è fermo. Volumi e immagine non si toccano.
            if c.status not in ("exited", "created", "dead"):
                raise ValueError("Ferma il container prima di rimuoverlo")
            c.remove(v=False, force=False)
        else:
            raise ValueError("Azione non valida")
    except APIError as e:
        raise RuntimeError(e.explanation or str(e)) from e
    _stats_cache.pop(c.id, None)
    return c.name


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def logs(name: str, tail: int = 200) -> str:
    c = _get(name)
    raw = c.logs(tail=max(1, min(tail, 2000)), timestamps=True, stdout=True, stderr=True)
    return _ANSI.sub("", raw.decode("utf-8", errors="replace"))


JOB_LABEL = "pi-dashboard.job"      # container temporanei che eseguono un lavoro sull'host (aggiornamenti, controlli)


def compose_projects() -> dict[str, dict]:
    """Progetti Compose letti dai label dei container: cartella, file compose, container e immagini."""
    cl = client()
    try:
        containers = cl.containers.list(all=True)
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    images: dict[str, dict] = {}
    out: dict[str, dict] = {}
    for c in containers:
        lb = c.labels or {}
        if lb.get(JOB_LABEL):
            continue
        p = lb.get("com.docker.compose.project") or ""
        d = out.setdefault(p, {"name": p, "working_dir": lb.get("com.docker.compose.project.working_dir") or "",
                               "config_files": [f for f in (lb.get("com.docker.compose.project.config_files") or "").split(",") if f],
                               "containers": [], "images": [], "has_self": False})
        d["containers"].append(c.name)
        d["has_self"] = d["has_self"] or _is_self(c)
        img_id = c.attrs.get("Image") or ""
        if img_id not in images:
            try:
                a = cl.images.get(img_id).attrs
                images[img_id] = {"digests": a.get("RepoDigests") or [], "created": a.get("Created")}
            except DockerException:
                images[img_id] = {"digests": [], "created": None}
        d["images"].append({"container": c.name, "service": lb.get("com.docker.compose.service"),
                            "ref": (c.attrs.get("Config") or {}).get("Image") or "", "id": img_id, **images[img_id]})
    return out


def registry_digest(ref: str) -> str:
    """Digest dell'immagine pubblicata nel registro per quel riferimento (solo lettura, niente download)."""
    try:
        return client().images.get_registry_data(ref).id
    except DockerException as e:
        raise RuntimeError(getattr(e, "explanation", None) or str(e)) from e


def run_host_job(kind: str, target: str, script: str, labels: dict | None = None) -> str:
    """Esegue uno script sull'host con un container temporaneo che entra nei namespace di PID 1 (come via SSH).
    Il container resta finché la dashboard non ne ha letto log ed esito: sopravvive anche al riavvio della dashboard."""
    now = int(time.time())
    name = f"pidash-{kind}-{re.sub(r'[^a-z0-9_.-]+', '-', target.lower()).strip('-') or 'host'}-{now}"[:63]
    try:
        client().containers.run(
            config.SELF_IMAGE, ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "sh", "-c", script],
            privileged=True, pid_mode="host", detach=True, entrypoint="", name=name,
            labels={JOB_LABEL: kind, "pi-dashboard.target": target, "pi-dashboard.started": str(now), **(labels or {})})
    except DockerException as e:
        raise RuntimeError(getattr(e, "explanation", None) or str(e)) from e
    return name


def run_image_job(kind: str, target: str, argv: list[str]) -> str:
    """Come run_host_job, ma il comando gira nell'immagine della dashboard (non sull'host), con accesso ai dischi:
    serve a smartctl, che è nell'immagine e legge i dischi del Raspberry."""
    now = int(time.time())
    name = f"pidash-{kind}-{target}-{now}"[:63]
    try:
        client().containers.run(config.SELF_IMAGE, argv, privileged=True, detach=True, entrypoint="", name=name,
                                labels={JOB_LABEL: kind, "pi-dashboard.target": target, "pi-dashboard.started": str(now)})
    except DockerException as e:
        raise RuntimeError(getattr(e, "explanation", None) or str(e)) from e
    return name


def space_details() -> dict:
    """Spazio per container (strato scrivibile), immagine e volume, più i volumi e le cartelle che ogni container usa."""
    cl = client()
    try:
        df = cl.df()
        containers = cl.containers.list(all=True)
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    rw = {c["Id"]: c.get("SizeRw") for c in df.get("Containers") or []}
    images = {i["Id"]: max(i.get("Size") or 0, 0) for i in df.get("Images") or []}
    used: dict[str, list[str]] = {}
    out = []
    for c in containers:
        lb = c.labels or {}
        if lb.get(JOB_LABEL):
            continue
        mounts = c.attrs.get("Mounts") or []
        vols = [m["Name"] for m in mounts if m.get("Type") == "volume" and m.get("Name")]
        binds = [m["Source"] for m in mounts if m.get("Type") == "bind" and m.get("Source")]
        for v in vols:
            used.setdefault(v, []).append(c.name)
        out.append({"name": c.name, "project": lb.get("com.docker.compose.project"), "image": (c.attrs.get("Config") or {}).get("Image"),
                    "image_id": c.attrs.get("Image") or "", "rw": rw.get(c.id), "volumes": vols, "binds": binds})
    vols = []
    for v in df.get("Volumes") or []:
        size = (v.get("UsageData") or {}).get("Size")
        vols.append({"name": v["Name"], "size": size if isinstance(size, int) and size >= 0 else None,
                     "used_by": used.get(v["Name"], []), "mountpoint": v.get("Mountpoint")})
    cache = sum(max(b.get("Size") or 0, 0) for b in df.get("BuildCache") or [])
    return {"containers": out, "volumes": vols, "images": images, "build_cache": cache}


def host_jobs(kind: str | None = None) -> list[dict]:
    try:
        lst = client().containers.list(all=True, filters={"label": JOB_LABEL})
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    out = []
    for c in lst:
        lb, st = c.labels or {}, c.attrs.get("State") or {}
        if kind and lb.get(JOB_LABEL) != kind:
            continue
        out.append({"name": c.name, "kind": lb.get(JOB_LABEL), "target": lb.get("pi-dashboard.target", ""),
                    "action": lb.get("pi-dashboard.action"),
                    "started": int(lb.get("pi-dashboard.started") or 0), "running": c.status in ("running", "created"),
                    "exit_code": st.get("ExitCode"), "finished_at": st.get("FinishedAt")})
    return out


def _job(name: str):
    c = _get(name)
    if not (c.labels or {}).get(JOB_LABEL):
        raise LookupError("Lavoro non trovato")
    return c


def job_logs(name: str, tail: int = 600) -> str:
    raw = _job(name).logs(tail=tail, stdout=True, stderr=True)
    return _ANSI.sub("", raw.decode("utf-8", errors="replace"))


def remove_job(name: str) -> None:
    try:
        _job(name).remove(force=True)
    except (LookupError, DockerException):
        pass


def reboot_host(action_name: str) -> None:
    """Riavvia/spegne l'host con un container helper che entra nei namespace di PID 1."""
    cmd = {"reboot": "systemctl reboot --force --force || reboot -f",
           "shutdown": "systemctl poweroff --force --force || poweroff -f"}[action_name]
    client().containers.run(
        config.SELF_IMAGE,
        ["nsenter", "-t", "1", "-m", "-u", "-i", "-n", "-p", "--", "sh", "-c", f"sleep 2; {cmd}"],
        privileged=True, pid_mode="host", remove=True, detach=True, entrypoint="",
    )


# ---------------------------------------------------------------- dettagli, spazio, pulizia
def details(name: str) -> dict:
    """Riepilogo di `docker inspect` senza valori delle variabili d'ambiente (possono contenere segreti)."""
    a = _get(name).attrs
    cfg, st, host = a.get("Config", {}), a.get("State", {}), a.get("HostConfig", {})
    nets = (a.get("NetworkSettings", {}).get("Networks") or {})
    return {
        "name": a.get("Name", "").lstrip("/"), "id": (a.get("Id") or "")[:12], "image": cfg.get("Image"),
        "created": a.get("Created"), "started_at": st.get("StartedAt"), "finished_at": st.get("FinishedAt"),
        "status": st.get("Status"), "exit_code": st.get("ExitCode"), "oom_killed": bool(st.get("OOMKilled")),
        "error": st.get("Error") or None, "restart_count": a.get("RestartCount", 0),
        "restart_policy": (host.get("RestartPolicy") or {}).get("Name") or "no",
        "command": " ".join((cfg.get("Entrypoint") or []) + (cfg.get("Cmd") or [])) or None,
        "user": cfg.get("User") or "root", "workdir": cfg.get("WorkingDir") or None,
        "network_mode": host.get("NetworkMode"),
        "networks": [{"name": n, "ip": v.get("IPAddress") or None} for n, v in nets.items()],
        "mounts": [{"source": m.get("Source") or m.get("Name"), "target": m.get("Destination"),
                    "rw": bool(m.get("RW")), "type": m.get("Type")} for m in a.get("Mounts", [])],
        "env_names": sorted(e.split("=", 1)[0] for e in (cfg.get("Env") or [])),
        "project": (cfg.get("Labels") or {}).get("com.docker.compose.project"),
        "memory_limit": host.get("Memory") or None,
    }


def usage() -> dict:
    """Spazio occupato da Docker (come `docker system df`) e quanto si può recuperare."""
    try:
        df = client().df()
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    images = df.get("Images") or []
    unused = [i for i in images if not i.get("Containers")]
    dangling = [i for i in images if not (i.get("RepoTags") or []) or i.get("RepoTags") == ["<none>:<none>"]]
    vols = df.get("Volumes") or []
    cache = df.get("BuildCache") or []
    pos = lambda n: n if isinstance(n, int) and n > 0 else 0
    return {
        "images": {"count": len(images), "size": sum(pos(i.get("Size")) for i in images),
                   "unused_size": sum(pos(i.get("Size")) for i in unused), "unused_count": len(unused),
                   "dangling_count": len(dangling), "dangling_size": sum(pos(i.get("Size")) for i in dangling)},
        "containers": {"count": len(df.get("Containers") or []),
                       "size": sum(pos(c.get("SizeRw")) for c in df.get("Containers") or [])},
        "volumes": {"count": len(vols), "size": sum(pos((v.get("UsageData") or {}).get("Size")) for v in vols)},
        "build_cache": {"count": len(cache), "size": sum(pos(b.get("Size")) for b in cache),
                        "reclaimable": sum(pos(b.get("Size")) for b in cache if not b.get("InUse"))},
    }


def _split_port(spec: str) -> tuple[int | None, str]:
    """'80/tcp' -> (80, 'tcp')"""
    num, _, proto = (spec or "").partition("/")
    return (int(num) if num.isdigit() else None), (proto or "tcp")


def _is_tailscale_image(image: str) -> bool:
    """tailscale/tailscale, ghcr.io/tailscale/tailscale:v1.80, tailscale/tailscale@sha256:..."""
    last = (image or "").split("@", 1)[0].rsplit("/", 1)[-1]
    return last.split(":", 1)[0] == "tailscale"


def port_bindings() -> list[dict]:
    """Porte dell'host usate da ogni container, anche fermo (al prossimo avvio serviranno di nuovo).
    Per i container con rete host, che non pubblicano porte, quelle dichiarate dall'immagine (EXPOSE)."""
    try:
        containers = client().containers.list(all=True)
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    out = []
    for c in containers:
        a = c.attrs
        host, cfg = a.get("HostConfig") or {}, a.get("Config") or {}
        running = c.status == "running"
        # in esecuzione: le porte reali; fermo: quelle configurate, che userà quando riparte
        src = (a.get("NetworkSettings") or {}).get("Ports") if running else host.get("PortBindings")
        binds = []
        for cport, lst in (src or {}).items():
            num, proto = _split_port(cport)
            for b in lst or []:
                hp = str((b or {}).get("HostPort") or "")
                if hp.isdigit():
                    binds.append({"host_ip": b.get("HostIp") or "", "host_port": int(hp), "container_port": num, "proto": proto})
        mode = host.get("NetworkMode") or ""
        exposed = []
        if mode == "host":
            for spec in cfg.get("ExposedPorts") or {}:
                num, proto = _split_port(spec)
                if num:
                    exposed.append({"port": num, "proto": proto})
        image = cfg.get("Image") or ""
        ts_socket = next((e.split("=", 1)[1] for e in cfg.get("Env") or [] if e.startswith("TS_SOCKET=")), "")
        labels = c.labels or {}
        out.append({"id": c.id, "name": c.name, "status": c.status, "image": image,
                    "project": labels.get("com.docker.compose.project"), "service": labels.get("com.docker.compose.service"),
                    "network_mode": mode, "bindings": binds, "exposed": exposed, "is_self": _is_self(c),
                    # container Tailscale "sidecar": il socket di tailscaled è /tmp/tailscaled.sock se non è indicato altro
                    "tailscale": _is_tailscale_image(image), "ts_socket": ts_socket or "/tmp/tailscaled.sock"})
    return out


def exec_json(name: str, cmd: list[str]):
    """Esegue un comando di sola lettura nel container e ne interpreta l'uscita come JSON."""
    c = _get(name)
    try:
        r = c.exec_run(cmd, stdout=True, stderr=False)
    except APIError as e:
        raise RuntimeError(e.explanation or str(e)) from e
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    if r.exit_code != 0:
        raise RuntimeError(f"Il comando è terminato con il codice {r.exit_code}")
    text = (r.output or b"").decode("utf-8", errors="replace").strip()
    return json.loads(text) if text else None


def prune(what: str) -> dict:
    """Pulizia sicura: solo immagini senza nome e cache di build. Non tocca container né volumi."""
    cl = client()
    try:
        if what == "images":
            r = cl.images.prune(filters={"dangling": True})
            return {"reclaimed": r.get("SpaceReclaimed", 0), "removed": len(r.get("ImagesDeleted") or [])}
        if what == "build_cache":
            r = cl.api.prune_builds()
            return {"reclaimed": r.get("SpaceReclaimed", 0), "removed": len(r.get("CachesDeleted") or [])}
    except APIError as e:
        raise RuntimeError(e.explanation or str(e)) from e
    except DockerException as e:
        raise DockerUnavailable(str(e)) from e
    raise ValueError("Operazione non valida")

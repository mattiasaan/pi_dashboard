"""Aggiornamenti dei progetti e del sistema.

- Controllo (sola lettura, ogni UPDATES_SCAN_HOURS ore): immagini più nuove nei registri, commit nuovi nel repository
  git di ogni progetto Compose (git ls-remote, senza scaricare nulla), pacchetti apt aggiornabili.
- Aggiornamento di un progetto dalla dashboard: git pull, docker compose pull, docker compose up -d --build.
  Gira sull'host in un container temporaneo che entra nei namespace di PID 1, come se lo lanciassi tu via SSH:
  usa il docker e il git del Raspberry, e git gira come il proprietario della cartella (chiavi SSH comprese).
"""
import logging
import os
import re
import shlex
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import config, db, docker_api, system

log = logging.getLogger("updates")

STATE_KEY = "updates"           # esito dell'ultimo controllo
HISTORY_KEY = "update_jobs"     # ultimi aggiornamenti eseguiti, con il log
HISTORY_MAX = 30
LOG_MAX = 40_000                # caratteri di log conservati per aggiornamento
SCAN_TIMEOUT = 300
_PROJECT = re.compile(r"[a-z0-9][a-z0-9_.-]{0,62}")
_SHA = re.compile(r"[0-9a-f]{40}")

_scan_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=4)
q = shlex.quote


# ------------------------------------------------------------------ progetti
def _owner(path: str) -> tuple[str, str]:
    """Proprietario di una cartella dell'host e la sua home: git gira come lui (niente «dubious ownership»)."""
    try:
        uid = os.stat(system.host_path(path)).st_uid
    except OSError:
        return "root", "/root"
    if uid == 0:
        return "root", "/root"
    try:
        for line in open(system.host_path("/etc/passwd"), encoding="utf-8", errors="replace"):
            f = line.rstrip("\n").split(":")
            if len(f) >= 6 and f[2] == str(uid):
                return f[0], f[5]
    except OSError:
        pass
    return str(uid), "/"


def projects() -> dict[str, dict]:
    """Progetti Compose con quello che serve per aggiornarli, e perché eventualmente non si può."""
    out = {}
    for name, p in docker_api.compose_projects().items():
        wd, files = p["working_dir"], p["config_files"]
        why = None
        if not name:
            why = "Container avviati senza Docker Compose: si aggiornano solo a mano"
        elif not _PROJECT.fullmatch(name):
            why = "Nome del progetto non valido"
        elif not wd or not wd.startswith("/") or not os.path.isdir(system.host_path(wd)):
            why = "Cartella del progetto non trovata sul Raspberry"
        elif not files or not all(f.startswith("/") and os.path.isfile(system.host_path(f)) for f in files):
            why = "File docker-compose non trovato sul Raspberry"
        git = bool(wd) and os.path.exists(system.host_path(os.path.join(wd, ".git")))
        user, home = _owner(wd) if wd else ("root", "/root")
        out[name] = {**p, "git": git, "owner": user, "home": home, "updatable": why is None and config.PROJECT_UPDATES,
                     "why": why if why or config.PROJECT_UPDATES else "Aggiornamenti dalla dashboard disattivati (PROJECT_UPDATES)"}
    return out


def _as_owner(user: str, home: str, cmd: str) -> str:
    """Un comando di shell eseguito come il proprietario del progetto, senza domande interattive."""
    env = (f"HOME={q(home)} GIT_TERMINAL_PROMPT=0 "
           "GIT_SSH_COMMAND='ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15'")
    if user == "root":
        return f"env {env} sh -c {q(cmd)}"
    return f"runuser -u {q(user)} -- env {env} sh -c {q(cmd)}"


# ------------------------------------------------------------------ controllo (sola lettura)
def scan_script(projs: dict[str, dict]) -> str:
    lines = ["export LC_ALL=C", "echo '##APT'",
             "if command -v apt >/dev/null 2>&1; then apt list --upgradable 2>/dev/null | grep -v '^Listing'; fi"]
    git_cmd = ('B=$(git rev-parse --abbrev-ref HEAD) && echo "branch $B" && echo "local $(git rev-parse HEAD)" '
               '&& R=$(timeout 40 git ls-remote origin "refs/heads/$B" | cut -f1) && echo "remote $R" '
               '&& if [ -n "$R" ] && git cat-file -e "$R^{commit}" 2>/dev/null; then echo "known"; fi')
    for name, p in projs.items():
        if p["git"] and _PROJECT.fullmatch(name or "-"):
            lines += [f"echo {q('##GIT ' + name)}",
                      f"cd {q(p['working_dir'])} && command -v git >/dev/null 2>&1 && "
                      f"{_as_owner(p['owner'], p['home'], git_cmd)} 2>&1 | tail -n 6"]
    lines.append("echo '##END'")
    return "\n".join(lines)


def parse_scan(text: str) -> tuple[dict, dict]:
    """Output dello script di controllo -> (pacchetti apt, stato git per progetto)."""
    apt, git, cur = [], {}, None
    for line in text.splitlines():
        line = line.strip()
        if line == "##APT":
            cur = "apt"
            continue
        if line.startswith("##GIT "):
            cur = line[6:]
            git[cur] = {}
            continue
        if line == "##END":
            cur = None
            continue
        if cur == "apt":
            m = re.match(r"([^/\s]+)/\S+\s+(\S+)\s+\S+(?:\s+\[upgradable from:\s*([^\]]+)\])?", line)
            if m:
                apt.append({"name": m.group(1), "to": m.group(2), "from": (m.group(3) or "").strip()})
        elif cur:
            k, _, v = line.partition(" ")
            if k in ("branch", "local", "remote"):
                git[cur][k] = v.strip()
            elif k == "known":
                git[cur]["known"] = True
            elif line:
                git[cur].setdefault("output", []).append(line[:200])
    for g in git.values():
        local, remote = g.get("local", ""), g.get("remote", "")
        if _SHA.fullmatch(remote) and _SHA.fullmatch(local):
            # commit remoto già presente qui (anche se diverso): il codice locale non è indietro
            g["behind"] = remote != local and not g.get("known")
        else:
            g["behind"] = None
            g["error"] = "Repository remoto non raggiungibile" + (f": {g['output'][-1]}" if g.get("output") else "")
        g.pop("known", None)
    return {"packages": apt[:300], "count": len(apt)}, git


def _image_state(img: dict) -> dict:
    out = {"container": img["container"], "service": img["service"], "ref": img["ref"], "update": None}
    ref = img["ref"]
    if not img["digests"]:
        out["local_build"] = True                    # costruita sul Pi: si aggiorna con il codice (build)
        return out
    if "@sha256:" in ref:
        out["pinned"] = True                         # fissata a una versione precisa: non cambia mai
        return out
    try:
        remote = docker_api.registry_digest(ref)
        out["update"] = not any(d.endswith("@" + remote) for d in img["digests"])
    except RuntimeError as e:
        out["error"] = str(e)[:160]
    return out


def _wait_job(name: str, timeout: float) -> tuple[str, int | None]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        job = next((j for j in docker_api.host_jobs() if j["name"] == name), None)
        if not job or not job["running"]:
            text = docker_api.job_logs(name, 2000)
            docker_api.remove_job(name)
            return text, job["exit_code"] if job else None
        time.sleep(2)
    docker_api.remove_job(name)
    raise TimeoutError("Controllo troppo lento")


def scan() -> dict:
    """Controlla tutto e salva l'esito. Può richiedere un minuto (registri e repository remoti)."""
    if not _scan_lock.acquire(blocking=False):
        return state()
    try:
        out = {"ts": int(time.time()), "projects": {}, "images": [], "apt": None, "error": None}
        try:
            projs = projects()
        except docker_api.DockerUnavailable as e:
            out["error"] = str(e)
            db.set_setting(STATE_KEY, out)
            return out
        imgs, seen = [], {}
        for p in projs.values():
            for img in p["images"]:
                imgs.append({**img, "project": p["name"]})
        refs = {}
        for img in imgs:                               # un controllo per immagine, anche se la usano più container
            refs.setdefault((img["ref"], img["id"]), img)
        for key, res in zip(refs, _pool.map(_image_state, refs.values())):
            seen[key] = res
        out["images"] = [{**seen[(i["ref"], i["id"])], "container": i["container"], "service": i["service"],
                          "project": i["project"]} for i in imgs]
        try:
            text, _ = _wait_job(docker_api.run_host_job("scan", "host", scan_script(projs)), SCAN_TIMEOUT)
            out["apt"], git = parse_scan(text)
            lists = system.host_path("/var/lib/apt/lists")
            out["apt"]["lists_ts"] = int(os.path.getmtime(lists)) if os.path.isdir(lists) else None
        except (RuntimeError, TimeoutError, LookupError, docker_api.DockerUnavailable) as e:
            log.warning("controllo sull'host non riuscito: %s", e)
            git = {}
            out["error"] = f"Controllo di git e apt non riuscito: {e}"[:200]
        for name, p in projs.items():
            imgs_p = [i for i in out["images"] if i["project"] == name]
            g = git.get(name) if p["git"] else None
            out["projects"][name] = {"git": g, "images_update": sum(1 for i in imgs_p if i.get("update")),
                                     "available": bool((g or {}).get("behind")) or any(i.get("update") for i in imgs_p)}
        db.set_setting(STATE_KEY, out)
        return out
    finally:
        _scan_lock.release()


def scan_async() -> bool:
    if _scan_lock.locked():
        return False
    threading.Thread(target=scan, name="updates-scan", daemon=True).start()
    return True


def scanning() -> bool:
    return _scan_lock.locked()


def state() -> dict:
    return db.get_setting(STATE_KEY, None) or {}


# ------------------------------------------------------------------ aggiornamento di un progetto
def update_script(p: dict, git_pull: bool, pull_images: bool, build: bool) -> str:
    files = " ".join(f"-f {q(f)}" for f in p["config_files"])
    dc = f"$DC -p {q(p['name'])} {files}"
    lines = ["set -e", "export LC_ALL=C",
             "if docker compose version >/dev/null 2>&1; then DC='docker compose'; "
             "elif command -v docker-compose >/dev/null 2>&1; then DC=docker-compose; "
             "else echo 'Docker Compose non trovato sul Raspberry'; exit 127; fi",
             f"cd {q(p['working_dir'])}", f"echo {q('Cartella: ' + p['working_dir'])}"]
    if git_pull and p["git"]:
        lines += ["echo; echo '▶ git pull'", _as_owner(p["owner"], p["home"], "git pull --ff-only 2>&1")]
    if pull_images:
        lines += ["echo; echo '▶ docker compose pull'", f"{dc} pull --ignore-pull-failures 2>&1"]
    lines += [f"echo; echo {q('▶ docker compose up -d' + (' --build' if build else ''))}",
              f"{dc} up -d{' --build' if build else ''} 2>&1", "echo; echo '✔ Aggiornamento completato'"]
    return "\n".join(lines)


def running_jobs() -> list[dict]:
    try:
        return [j for j in docker_api.host_jobs("update") if j["running"]]
    except docker_api.DockerUnavailable:
        return []


def start_update(name: str, git_pull: bool = True, pull_images: bool = True, build: bool = True) -> str:
    projs = projects()
    p = projs.get(name)
    if not p:
        raise LookupError("Progetto non trovato")
    if not p["updatable"]:
        raise PermissionError(p["why"] or "Questo progetto non si può aggiornare dalla dashboard")
    if any(j["target"] == name for j in running_jobs()):
        raise ValueError("Un aggiornamento di questo progetto è già in corso")
    job = docker_api.run_host_job("update", name, update_script(p, git_pull, pull_images, build))
    what = ", ".join(x for x, on in (("git pull", git_pull and p["git"]), ("pull delle immagini", pull_images),
                                    ("build", build), ("riavvio", True)) if on)
    db.add_event("info", "update", f"Aggiornamento di «{name}» avviato dalla dashboard ({what})")
    return job


def job_log(name: str) -> dict:
    """Log di un aggiornamento: dal container se è ancora lì, altrimenti dallo storico."""
    try:
        job = next((j for j in docker_api.host_jobs("update") if j["name"] == name), None)
    except docker_api.DockerUnavailable:
        job = None
    if job:
        return {"name": name, "project": job["target"], "running": job["running"], "ok": None if job["running"] else job["exit_code"] == 0,
                "log": docker_api.job_logs(name), "started": job["started"]}
    for h in history():
        if h["name"] == name:
            return {**h, "running": False}
    raise LookupError("Aggiornamento non trovato")


def history() -> list[dict]:
    return db.get_setting(HISTORY_KEY, []) or []


def poll_jobs() -> list[dict]:
    """Registra gli aggiornamenti finiti (anche quelli conclusi mentre la dashboard si riavviava) e pulisce i container."""
    try:
        done = [j for j in docker_api.host_jobs() if not j["running"]]
    except docker_api.DockerUnavailable:
        return []
    recorded = []
    hist = history()
    for j in done:
        if j["kind"] != "update":
            if time.time() - j["started"] > SCAN_TIMEOUT * 2:      # controlli rimasti orfani
                docker_api.remove_job(j["name"])
            continue
        try:
            text = docker_api.job_logs(j["name"], 2000)
        except (LookupError, docker_api.DockerUnavailable):
            text = ""
        ok = j["exit_code"] == 0
        rec = {"name": j["name"], "project": j["target"], "started": j["started"], "ended": int(time.time()),
               "ok": ok, "exit_code": j["exit_code"], "log": text[-LOG_MAX:]}
        hist.insert(0, rec)
        recorded.append(rec)
        dur = max(0, rec["ended"] - j["started"])
        if ok:
            db.add_event("info", "update", f"Progetto «{j['target']}» aggiornato ({dur // 60} min {dur % 60} s)")
        else:
            last = next((ln for ln in reversed(text.strip().splitlines()) if ln.strip()), "")
            db.add_event("crit", "update", f"Aggiornamento di «{j['target']}» non riuscito (codice {j['exit_code']}): {last[:160]}")
        docker_api.remove_job(j["name"])
    if recorded:
        db.set_setting(HISTORY_KEY, hist[:HISTORY_MAX])
    return recorded


def overview() -> dict:
    """Tutto quello che serve alla pagina: stato dei progetti, ultimo controllo, aggiornamenti in corso e recenti."""
    try:
        projs = projects()
        error = None
    except docker_api.DockerUnavailable as e:
        projs, error = {}, str(e)
    st = state()
    hist = history()
    out = {}
    for name, p in projs.items():
        s = (st.get("projects") or {}).get(name) or {}
        last = next((h for h in hist if h["project"] == name), None)
        out[name] = {"name": name, "working_dir": p["working_dir"], "config_files": p["config_files"], "git": p["git"],
                     "owner": p["owner"], "updatable": p["updatable"], "why": p["why"], "has_self": p["has_self"],
                     "containers": p["containers"], "status": s,
                     "images": [i for i in st.get("images", []) if i.get("project") == name],
                     "last": {k: last[k] for k in ("name", "started", "ended", "ok")} if last else None}
    return {"projects": out, "scan": {"ts": st.get("ts"), "error": st.get("error"), "running": scanning()},
            "apt": st.get("apt"), "running": running_jobs(), "error": error,
            "enabled": config.PROJECT_UPDATES, "count": sum(1 for p in out.values() if (p["status"] or {}).get("available"))}

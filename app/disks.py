"""Dischi: salute (SMART per HDD e SSD, informazioni della scheda SD, scritture al giorno, sola lettura, errori ext4)
e spazio occupato da container, volumi e cartelle dei progetti, con la crescita nel tempo.

SMART: smartctl gira una volta al giorno in un container temporaneo con l'immagine della dashboard (che lo contiene),
con accesso ai dischi. Con -n standby un disco a riposo non viene svegliato: si riprova più tardi.
"""
import json
import logging
import os
import re
import shlex
import threading
import time
from datetime import datetime

from . import alerts, config, db, docker_api, system

log = logging.getLogger("disks")

SMART_KEY = "smart_last"
SPACE_KEY = "space_last"
FS_KEY = "fs_state"
SYS = "/sys"
SPACE_BUDGET = 900               # secondi al massimo per misurare le cartelle (un HDD con milioni di file è lento)
SKIP_BINDS = ("/", "/proc", "/sys", "/dev", "/run", "/var/run", "/etc", "/usr", "/bin", "/sbin", "/lib", "/boot",
              "/var/lib/docker", "/tmp", "/host", "/root")
_smart_lock = threading.Lock()
_space_lock = threading.Lock()
_io_prev: dict[str, tuple[int, int]] = {}


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return ""


# ------------------------------------------------------------------ dischi fisici
def physical_disks() -> list[dict]:
    out = []
    try:
        names = sorted(os.listdir(f"{SYS}/block"))
    except OSError:
        return out
    for n in names:
        if n.startswith(("loop", "ram", "zram", "dm-", "md", "sr", "fd", "nbd")) or re.match(r"mmcblk\d+boot", n):
            continue
        base = f"{SYS}/block/{n}"
        size = int(_read(f"{base}/size") or 0) * 512
        if not size:
            continue
        rot = _read(f"{base}/queue/rotational") == "1"
        try:
            path = os.path.realpath(base)
        except OSError:
            path = ""
        usb = "/usb" in path
        if n.startswith("mmcblk"):
            kind = "eMMC" if _read(f"{base}/device/type") == "MMC" else "Scheda SD"
        elif n.startswith("nvme"):
            kind = "SSD NVMe"
        else:
            kind = ("Disco (HDD)" if rot else "SSD") + (" USB" if usb else "")
        model = " ".join(x for x in (_read(f"{base}/device/vendor"), _read(f"{base}/device/model") or _read(f"{base}/device/name")) if x)
        d = {"name": n, "dev": f"/dev/{n}", "kind": kind, "size": size, "rotational": rot, "usb": usb, "model": model or None}
        if n.startswith("mmcblk"):
            info = {k: _read(f"{base}/device/{k}") for k in ("manfid", "oemid", "date", "life_time", "pre_eol_info")}
            d["sd"] = {k: v for k, v in info.items() if v}
        out.append(d)
    return out


# ------------------------------------------------------------------ scritture al giorno (/proc/diskstats)
def sample_io(now: float | None = None, path: str = "/proc/diskstats") -> None:
    """Somma i byte letti e scritti di ogni disco nel giorno (ora del Raspberry). Un riavvio azzera i contatori: si riparte."""
    now = now or time.time()
    disks = {d["name"] for d in physical_disks()}
    day = datetime.fromtimestamp(now, system.local_tz()).strftime("%Y-%m-%d")
    rows = []
    for line in _read(path).splitlines():
        f = line.split()
        if len(f) < 10 or f[2] not in disks:
            continue
        rd, wr = int(f[5]) * 512, int(f[9]) * 512
        prev = _io_prev.get(f[2])
        _io_prev[f[2]] = (rd, wr)
        if prev is None:
            continue
        drd, dwr = (rd - prev[0], wr - prev[1]) if rd >= prev[0] and wr >= prev[1] else (rd, wr)
        rows.append((day, f[2], drd, dwr))
    if rows:
        db.disk_io_add(rows)


# ------------------------------------------------------------------ filesystem: sola lettura ed errori ext4
def check_fs(now: float | None = None) -> dict:
    """Un disco che passa da solo in sola lettura, o con errori ext4, di solito si sta guastando (tipico delle SD)."""
    st = db.get_setting(FS_KEY, None) or {}
    first = not st
    ro = []
    for line in _read("/proc/1/mounts" if os.access("/proc/1/mounts", os.R_OK) else "/proc/self/mounts").splitlines():
        p = line.split()
        if len(p) >= 4 and p[2] in ("ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs", "vfat", "exfat") \
                and not p[1].startswith(("/host", "/var/lib/docker", "/etc/", "/proc", "/sys")) \
                and p[3].split(",")[0] == "ro":
            ro.append({"device": p[0], "mount": p[1].replace("\\040", " ")})
    errors = {}
    try:
        for part in os.listdir(f"{SYS}/fs/ext4"):
            n = _read(f"{SYS}/fs/ext4/{part}/errors_count")
            if n.isdigit() and int(n):
                errors[part] = {"count": int(n), "last": int(_read(f"{SYS}/fs/ext4/{part}/last_error_time") or 0)}
    except OSError:
        pass
    before_ro = {r["mount"] for r in st.get("ro", [])}
    if not first:
        for r in ro:
            if r["mount"] not in before_ro:
                alerts.notify("crit", "disk", f"Il disco {r['device']} ({r['mount']}) è passato in sola lettura: di solito vuol dire "
                                              "che si sta guastando. Copia subito i dati importanti.")
        for part, e in errors.items():
            if e["count"] > (st.get("ext4", {}).get(part, {}).get("count", 0)):
                alerts.notify("warn", "disk", f"Errori del filesystem su {part}: {e['count']} in tutto. Controlla il disco (fsck) "
                                              "e guarda la sua salute nella pagina Dischi.")
    db.set_setting(FS_KEY, {"ro": ro, "ext4": errors, "ts": int(now or time.time())})
    return {"ro": ro, "ext4": errors}


# ------------------------------------------------------------------ SMART
SMART_SCRIPT = r"""
for d in %s; do
  echo "##DEV $d"
  out=$(smartctl -n standby -j -x "$d" 2>&1)
  case "$out" in *"Unknown USB bridge"*|*"specify device type"*) out=$(smartctl -n standby -j -x -d sat "$d" 2>&1);; esac
  echo "$out"
done
echo "##END"
"""


def parse_smart(text: str) -> dict:
    """Output dello script (un JSON di smartctl per disco) -> stato di ogni disco."""
    out, cur, buf = {}, None, []

    def flush():
        if cur is not None:
            out[cur] = _smart_one("\n".join(buf))
    for line in text.splitlines():
        if line.startswith("##DEV ") or line.startswith("##END"):
            flush()
            cur, buf = (line[6:].strip() if line.startswith("##DEV ") else None), []
        elif cur is not None:
            buf.append(line)
    return out


def _attr(table: list, *ids) -> int | None:
    for a in table:
        if a.get("id") in ids:
            return int((a.get("raw") or {}).get("value", 0))
    return None


def _norm(table: list, *ids) -> int | None:
    for a in table:
        if a.get("id") in ids:
            return a.get("value")
    return None


def _smart_one(text: str) -> dict:
    if "not found" in text and "smartctl" in text:
        return {"error": "smartctl non disponibile: aggiorna la dashboard (serve l'immagine nuova)"}
    try:
        j = json.loads(text[text.index("{"):])
    except (ValueError, json.JSONDecodeError):
        return {"error": "risposta di smartctl non leggibile"}
    msgs = " ".join(m.get("string", "") for m in (j.get("smartctl") or {}).get("messages", []))
    if "STANDBY" in msgs.upper():
        return {"standby": True}
    if not j.get("smart_status") and not j.get("nvme_smart_health_information_log") and not j.get("ata_smart_attributes"):
        return {"error": msgs or "il disco (o l'adattatore USB) non fornisce dati SMART"}
    table = (j.get("ata_smart_attributes") or {}).get("table", [])
    nv = j.get("nvme_smart_health_information_log") or {}
    d = {"model": j.get("model_name"), "serial": j.get("serial_number"), "passed": (j.get("smart_status") or {}).get("passed"),
         "temp": (j.get("temperature") or {}).get("current"), "hours": (j.get("power_on_time") or {}).get("hours"),
         "cycles": j.get("power_cycle_count"), "reallocated": _attr(table, 5), "pending": _attr(table, 197),
         "uncorrectable": _attr(table, 198), "crc": _attr(table, 199),
         "wear_left": _norm(table, 231, 233, 177, 202), "nvme_used": nv.get("percentage_used"),
         "media_errors": nv.get("media_errors"), "rotation": j.get("rotation_rate")}
    d.update(health_of(d))
    return d


def health_of(d: dict) -> dict:
    """Giudizio semplice: ok, attenzione o grave, con il perché."""
    issues, level = [], "ok"
    if d.get("passed") is False:
        return {"level": "grave", "issues": ["Il disco stesso dice che si sta guastando: copia subito i dati altrove."]}
    for key, text in (("reallocated", "settori già sostituiti"), ("pending", "settori illeggibili in attesa"),
                      ("uncorrectable", "settori non recuperabili"), ("media_errors", "errori del supporto")):
        v = d.get(key)
        if v:
            level = "grave" if key in ("pending", "uncorrectable") and v > 10 else "attenzione"
            issues.append(f"{v} {text}")
    if d.get("crc"):
        level = level if level == "grave" else "attenzione"
        issues.append(f"{d['crc']} errori di trasmissione: di solito il cavo o l'adattatore USB")
    temp = d.get("temp")
    if temp and temp >= (60 if d.get("rotation") else 70):
        level = level if level == "grave" else "attenzione"
        issues.append(f"temperatura alta ({temp} °C)")
    used = d.get("nvme_used")
    if used is None and d.get("wear_left") is not None and not d.get("rotation"):
        used = 100 - d["wear_left"]
    if used is not None and used >= 80:
        level = level if level == "grave" else "attenzione"
        issues.append(f"usurato al {used}%")
    return {"level": level, "issues": issues, "wear_used": used}


def smart_scan() -> dict:
    """Legge SMART di tutti i dischi (una volta al giorno, o a mano). Avviso se un valore peggiora."""
    if not _smart_lock.acquire(blocking=False):
        return smart_last()
    try:
        devs = [d["dev"] for d in physical_disks() if not d["name"].startswith("mmcblk")]
        res = {"ts": int(time.time()), "disks": {}, "error": None}
        if not devs:
            res["error"] = None
        elif not config.DOCKER_ENABLED:
            res["error"] = "Per leggere SMART serve Docker (DOCKER_ENABLED=true)"
        else:
            try:
                script = SMART_SCRIPT % " ".join(shlex.quote(d) for d in devs if re.fullmatch(r"/dev/[a-z0-9]+", d))
                name = docker_api.run_image_job("smart", "disks", ["sh", "-c", script])
                text, _ = _wait(name, 300)
                res["disks"] = parse_smart(text)
            except Exception as e:
                res["error"] = f"Lettura SMART non riuscita: {e}"[:200]
        prev = (smart_last() or {}).get("disks", {})
        for dev, d in res["disks"].items():
            p = prev.get(dev) or {}
            if d.get("standby") and p and not p.get("standby"):
                res["disks"][dev] = {**p, "standby_now": True}          # a riposo: teniamo l'ultima lettura buona
                continue
            worse = [k for k in ("reallocated", "pending", "uncorrectable", "media_errors", "crc")
                     if (d.get(k) or 0) > (p.get(k) or 0) and p.get("model")]
            if worse or (d.get("level") == "grave" and p.get("level") != "grave"):
                alerts.notify("crit" if d.get("level") == "grave" else "warn", "disk",
                              f"Disco {dev} ({d.get('model') or ''}): " + "; ".join(d.get("issues") or ["valori SMART peggiorati"]))
        db.set_setting(SMART_KEY, res)
        return res
    finally:
        _smart_lock.release()


def _wait(name: str, timeout: float) -> tuple[str, int | None]:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        job = next((j for j in docker_api.host_jobs() if j["name"] == name), None)
        if not job or not job["running"]:
            text = docker_api.job_logs(name, 5000)
            docker_api.remove_job(name)
            return text, job["exit_code"] if job else None
        time.sleep(2)
    docker_api.remove_job(name)
    raise TimeoutError("troppo lento")


def smart_async() -> bool:
    if _smart_lock.locked():
        return False
    threading.Thread(target=smart_scan, name="smart", daemon=True).start()
    return True


def smart_last() -> dict | None:
    return db.get_setting(SMART_KEY, None)


# ------------------------------------------------------------------ spazio per container, volume e cartella
def dir_size(path: str, deadline: float) -> tuple[int, bool]:
    """Spazio davvero occupato (blocchi) da una cartella, senza seguire i collegamenti. (byte, completo?)"""
    total, stack, dev = 0, [path], None
    try:
        dev = os.stat(path).st_dev
    except OSError:
        return 0, True
    while stack:
        if time.monotonic() > deadline:
            return total, False
        p = stack.pop()
        try:
            with os.scandir(p) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if e.is_dir(follow_symlinks=False):
                        if not dev or not st.st_dev or st.st_dev == dev:      # niente altri dischi montati dentro
                            stack.append(e.path)
                    else:
                        total += getattr(st, "st_blocks", 0) * 512 or st.st_size
        except OSError:
            continue
    return total, True


def _measurable(path: str) -> bool:
    """Solo le cartelle dei progetti: niente file singoli (docker.sock, localtime) né cartelle di sistema."""
    if not path.startswith("/") or path.rstrip("/") in SKIP_BINDS or path == "/":
        return False
    if any(path.startswith(p + "/") for p in SKIP_BINDS if p != "/"):
        return False
    return os.path.isdir(system.host_path(path))


def space_scan(measure_dirs: bool = True) -> dict:
    """Spazio di ogni container (strato scrivibile, immagine, volumi, cartelle) e dei volumi; salvato anche giorno per giorno."""
    if not _space_lock.acquire(blocking=False):
        return space_last() or {}
    try:
        res = {"ts": int(time.time()), "error": None, "containers": [], "volumes": [], "dirs": {}, "images": {}, "partial": False}
        try:
            info = docker_api.space_details()
        except docker_api.DockerUnavailable as e:
            res["error"] = str(e)
            db.set_setting(SPACE_KEY, res)
            return res
        res.update(containers=info["containers"], volumes=info["volumes"], images=info["images"], build_cache=info["build_cache"])
        prev = (space_last() or {}).get("dirs", {})
        deadline = time.monotonic() + SPACE_BUDGET
        paths = sorted({b for c in info["containers"] for b in c["binds"] if _measurable(b)})
        for p in paths:
            if not measure_dirs:
                if p in prev:
                    res["dirs"][p] = prev[p]
                continue
            size, complete = dir_size(system.host_path(p), deadline)
            res["dirs"][p] = {"size": size, "complete": complete}
            res["partial"] = res["partial"] or not complete
        day = datetime.fromtimestamp(res["ts"], system.local_tz()).strftime("%Y-%m-%d")
        rows = [(day, "vol", v["name"], v["size"]) for v in res["volumes"] if v["size"] is not None]
        rows += [(day, "dir", p, d["size"]) for p, d in res["dirs"].items() if d.get("complete")]
        rows += [(day, "ctr", c["name"], c["rw"] or 0) for c in res["containers"]]
        db.space_add(rows)
        db.set_setting(SPACE_KEY, res)
        return res
    finally:
        _space_lock.release()


def space_async(measure_dirs: bool = True) -> bool:
    if _space_lock.locked():
        return False
    threading.Thread(target=space_scan, args=(measure_dirs,), name="space", daemon=True).start()
    return True


def space_last() -> dict | None:
    return db.get_setting(SPACE_KEY, None)


def space_overview() -> dict:
    """Per progetto: container, volumi e cartelle, con il totale e quanto è cresciuto in 7 giorni."""
    s = space_last() or {}
    if not s.get("containers") and not s.get("volumes"):
        return {"ts": s.get("ts"), "error": s.get("error"), "projects": [], "orphans": [], "running": _space_lock.locked()}
    week = db.space_at(int(time.time()) - 7 * 86400)
    vols = {v["name"]: v for v in s["volumes"]}
    projects: dict[str, dict] = {}
    for c in s["containers"]:
        p = projects.setdefault(c["project"] or "", {"name": c["project"] or "", "containers": [], "volumes": {}, "dirs": {},
                                                     "images": {}})
        p["containers"].append({"name": c["name"], "rw": c["rw"], "image": c["image"]})
        p["images"][c["image_id"]] = s["images"].get(c["image_id"], 0)
        for v in c["volumes"]:
            if v in vols:
                p["volumes"][v] = vols[v]["size"]
        for b in c["binds"]:
            d = s["dirs"].get(b)
            if d:
                p["dirs"][b] = d
    out = []
    for p in projects.values():
        rw = sum(c["rw"] or 0 for c in p["containers"])
        vol = sum(v or 0 for v in p["volumes"].values())
        dirs = sum(d["size"] for d in p["dirs"].values())
        img = sum(p["images"].values())
        old = sum(week.get(("ctr", c["name"]), 0) for c in p["containers"]) + sum(week.get(("vol", v), 0) for v in p["volumes"]) \
            + sum(week.get(("dir", d), 0) for d in p["dirs"])
        has_old = any(("ctr", c["name"]) in week for c in p["containers"]) or any(("vol", v) in week for v in p["volumes"])
        out.append({"name": p["name"], "total": rw + vol + dirs + img, "data": rw + vol + dirs, "images": img, "rw": rw,
                    "volumes": [{"name": k, "size": v, "growth": (v - week[("vol", k)]) if ("vol", k) in week and v is not None else None}
                                for k, v in p["volumes"].items()],
                    "dirs": [{"path": k, "size": d["size"], "complete": d.get("complete", True),
                              "growth": d["size"] - week[("dir", k)] if ("dir", k) in week else None} for k, d in p["dirs"].items()],
                    "containers": p["containers"], "growth": (rw + vol + dirs - old) if has_old else None})
    orphans = [v for v in s["volumes"] if not v["used_by"]]
    return {"ts": s["ts"], "error": s.get("error"), "partial": s.get("partial"), "running": _space_lock.locked(),
            "projects": sorted(out, key=lambda p: -p["total"]), "orphans": orphans,
            "images_total": sum(s.get("images", {}).values()), "build_cache": s.get("build_cache")}


# ------------------------------------------------------------------ tutto per la pagina e per Telegram
def overview() -> dict:
    disks = physical_disks()
    smart = smart_last() or {}
    fs = db.get_setting(FS_KEY, None) or {}
    io = db.disk_io_summary(7)
    parts = system.disk_partitions()
    for d in disks:
        d["smart"] = (smart.get("disks") or {}).get(d["dev"])
        d["io"] = io.get(d["name"])
        d["partitions"] = [p for p in parts if re.sub(r"p?\d+$", "", os.path.basename(p["device"])) == d["name"]
                           or os.path.basename(p["device"]) == d["name"]]
        d["level"] = (d["smart"] or {}).get("level") or ("attenzione" if d.get("sd", {}).get("pre_eol_info") in ("0x02", "0x03") else None)
    return {"disks": disks, "smart": {"ts": smart.get("ts"), "error": smart.get("error"), "running": _smart_lock.locked()},
            "fs": fs, "space": space_overview(), "forecast": db.disk_forecast()}


HEALTH_TEXT = {"ok": "✅ in salute", "attenzione": "⚠️ da tenere d'occhio", "grave": "❌ a rischio"}


def summary_text() -> str:
    o = overview()
    lines = ["💽 Dischi"]
    for d in o["disks"]:
        sm = d.get("smart") or {}
        state = HEALTH_TEXT.get(d.get("level") or "", "salute non letta")
        wr = (d.get("io") or {}).get("avg_write")
        extra = (f", {sm['temp']} °C" if sm.get("temp") else "") + (f", scrive {round(wr / 1024 ** 3, 1)} GB al giorno" if wr else "")
        lines.append(f"{d['name']} ({d['kind']}, {round(d['size'] / 1024 ** 3)} GB): {state}{extra}")
        for i in sm.get("issues") or []:
            lines.append(f"  · {i}")
    for r in (o["fs"].get("ro") or []):
        lines.append(f"❌ {r['mount']} è in sola lettura")
    sp = o["space"]
    if sp["projects"]:
        top = [f"{p['name'] or 'altri'} {round(p['total'] / 1024 ** 3, 1)} GB" for p in sp["projects"][:4]]
        lines.append("Più spazio: " + ", ".join(top))
    return "\n".join(lines)

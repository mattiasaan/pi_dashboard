"""Episodi di carico: la CPU o la memoria restano sopra una soglia per molti minuti.

Ogni episodio viene salvato con inizio, fine, media, picco e i processi che lo causavano (letti ogni 15 secondi
finché dura). Così nello Storico si vede chi ha tenuto occupato il Raspberry anche a giorni di distanza.
Un episodio in corso si salva ogni minuto: se il Raspberry si blocca o si riavvia (per esempio per la memoria
esaurita) resta comunque registrato, segnato come interrotto.
"""
import logging
import time
from pathlib import Path
from typing import Callable

import psutil

from . import alerts, config, db, docker_api, ports

log = logging.getLogger("episodes")

GRACE = 90          # secondi sotto soglia prima di chiudere: un calo breve non spezza l'episodio
PROC_EVERY = 15     # secondi tra due letture dei processi mentre la soglia è superata
SAVE_EVERY = 60     # secondi tra due salvataggi di un episodio in corso
KEEP = 40           # processi seguiti per episodio
TOP = 5             # processi salvati con l'episodio
KINDS = ("cpu", "mem")
LABEL = {"cpu": "CPU", "mem": "Memoria"}


# ------------------------------------------------------------------ processi
def sample_processes() -> list[dict]:
    """CPU (in % del totale, come nella pagina Processi) e memoria di ogni processo dell'host."""
    ncpu = psutil.cpu_count() or 1
    out = []
    for p in psutil.process_iter(["pid", "name", "cmdline", "memory_info", "username"]):
        try:
            info = p.info
            mem = info["memory_info"]
            out.append({"pid": info["pid"], "name": info["name"] or "?", "cmd": " ".join(info["cmdline"] or [])[:200],
                        "user": info["username"], "cpu": p.cpu_percent(None) / ncpu, "rss": mem.rss if mem else 0})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return out


_names: tuple[float, dict] = (0.0, {})


def _container_names() -> dict:
    """id breve -> nome dei container, letto da Docker al massimo una volta al minuto."""
    global _names
    if time.monotonic() - _names[0] < 60:
        return _names[1]
    names: dict = {}
    if config.DOCKER_ENABLED:
        try:
            names = {c["id"][:12]: c["name"] for c in docker_api.list_containers(with_stats=False)}
        except Exception:                                   # Docker spento: si mostra l'id
            names = {}
    _names = (time.monotonic(), names)
    return names


def origin(pid: int, proc: str = "/proc") -> dict:
    """Container o servizio systemd di un processo (con pid: host si legge il cgroup dei processi dell'host)."""
    try:
        cg = ports.parse_cgroup(Path(proc, str(pid), "cgroup").read_text(errors="replace"))
    except OSError:
        return {}
    if cg.get("container_id"):
        cid = cg["container_id"][:12]
        return {"container": _container_names().get(cid, cid)}
    return {"unit": cg["unit"]} if cg.get("unit") else {}


# ------------------------------------------------------------------ testi
def _num(v: float, d: int = 0) -> str:
    return f"{v:.{d}f}".replace(".", ",")


def _size(b: float) -> str:
    return f"{_num(b / 1024 ** 3, 1)} GB" if b >= 1024 ** 3 else f"{_num(b / 1024 ** 2)} MB"


def _dur(sec: float) -> str:
    m = max(1, round(sec / 60))
    if m < 90:
        return f"{m} min"
    if m < 2 * 1440:
        return f"{m // 60} h {m % 60} min" if m % 60 else f"{m // 60} h"
    return f"{round(m / 1440)} giorni"


def describe(ep: dict) -> str:
    """Il testo dell'evento: quanto, per quanto e per colpa di chi."""
    text = (f"{LABEL[ep['kind']]} oltre {_num(ep['threshold'])}% per {_dur(ep['end'] - ep['start'])} "
            f"(media {_num(ep['avg'] or 0)}%, picco {_num(ep['peak'] or 0)}%)")
    parts = []
    for p in ep.get("procs", [])[:3]:
        amount = f"{_num(p['cores'], 1)} core" if ep["kind"] == "cpu" else f"fino a {_size(p['rss'])}"
        where = f", container {p['container']}" if p.get("container") else f", servizio {p['unit']}" if p.get("unit") else ""
        parts.append(f"{p['name']} ({amount}{where})")
    if parts:
        text += ": soprattutto " + ", ".join(parts)
    if ep.get("interrupted"):
        text += ". Interrotto da un riavvio della dashboard o del Raspberry"
    return text


# ------------------------------------------------------------------ rilevamento
class Tracker:
    """Apre un episodio quando la soglia è superata e lo registra solo se dura almeno i minuti impostati."""

    def __init__(self, settings_fn: Callable[[], dict] = alerts.load_settings,
                 sampler: Callable[[], list[dict]] = sample_processes, origin_fn: Callable[[int], dict] = origin):
        self.settings_fn, self.sampler, self.origin_fn = settings_fn, sampler, origin_fn
        self.open: dict[str, dict] = {}
        self._last_sample = 0.0

    def start(self) -> None:
        """Chiude gli episodi rimasti aperti da un riavvio e li annota negli eventi."""
        for ep in db.close_dangling_episodes():
            db.add_event("warn", "load", describe(ep), ep["end"])

    def feed(self, snap: dict, now: float) -> None:
        s = self.settings_fn()
        enabled = bool(s.get("episodes", True))
        for kind in KINDS:
            v, ep = snap.get(kind), self.open.get(kind)
            above = enabled and v is not None and v >= s["ep_" + kind]
            if above and ep is None:
                ep = self.open[kind] = {"kind": kind, "start": now, "last_above": now, "threshold": s["ep_" + kind],
                                        "peak": v, "sum": 0.0, "n": 0, "sum_at": 0.0, "n_at": 0, "procs": {},
                                        "samples": 0, "origins": {}, "id": None, "saved": 0.0}
            if ep is None:
                continue
            if v is not None:
                ep["sum"] += v
                ep["n"] += 1
            if above:
                ep["last_above"] = now
                ep["peak"] = max(ep["peak"], v)
                ep["sum_at"], ep["n_at"] = ep["sum"], ep["n"]     # la media si ferma all'ultimo istante sopra soglia
            elif not enabled or now - ep["last_above"] >= GRACE:
                self._close(ep)
                continue
            if ep["last_above"] - ep["start"] >= s["ep_minutes"] * 60:
                self._save(ep, now)
        if self.open and now - self._last_sample >= PROC_EVERY:
            self._last_sample = now
            try:
                procs = self.sampler()
            except Exception:
                log.exception("lettura dei processi non riuscita")
                procs = []
            for ep in self.open.values():
                self._add(ep, procs)

    def flush(self, now: float) -> None:
        """Alla chiusura della dashboard salva gli episodi in corso (al prossimo avvio risulteranno interrotti)."""
        for ep in self.open.values():
            if ep["id"] is not None:
                db.episode_update(ep["id"], int(now), *self._stats(ep), self._top(ep))

    # -- interni
    def _add(self, ep: dict, procs: list[dict]) -> None:
        ep["samples"] += 1
        table = ep["procs"]
        for p in procs:
            t = table.get(p["pid"])
            if t is None or t["name"] != p["name"]:             # PID nuovo o riusato da un altro programma
                if p["cpu"] <= 0 and p["rss"] < 20 * 1024 ** 2:
                    continue
                t = table[p["pid"]] = {"pid": p["pid"], "name": p["name"], "cmd": p["cmd"], "user": p["user"],
                                       "cpu_sum": 0.0, "rss_sum": 0, "rss_max": 0}
            t["cpu_sum"] += p["cpu"]
            t["rss_sum"] += p["rss"]
            t["rss_max"] = max(t["rss_max"], p["rss"])
        if len(table) > KEEP * 2:
            keep = sorted(table.values(), key=self._rank(ep), reverse=True)[:KEEP]
            ep["procs"] = {t["pid"]: t for t in keep}

    @staticmethod
    def _rank(ep: dict):
        return (lambda t: t["cpu_sum"]) if ep["kind"] == "cpu" else (lambda t: t["rss_sum"])

    def _top(self, ep: dict) -> list[dict]:
        n, ncpu = max(ep["samples"], 1), psutil.cpu_count() or 1
        out = []
        for t in sorted(ep["procs"].values(), key=self._rank(ep), reverse=True)[:TOP]:
            cpu = t["cpu_sum"] / n
            if (cpu < 1 if ep["kind"] == "cpu" else t["rss_max"] < 20 * 1024 ** 2):
                continue                                        # rumore: non ha contribuito
            if t["pid"] not in ep["origins"]:
                try:
                    ep["origins"][t["pid"]] = self.origin_fn(t["pid"])
                except Exception:
                    ep["origins"][t["pid"]] = {}
            out.append({"pid": t["pid"], "name": t["name"], "cmd": t["cmd"], "user": t["user"], "cpu": round(cpu, 1),
                        "cores": round(cpu * ncpu / 100, 2), "rss": t["rss_max"], **ep["origins"][t["pid"]]})
        return out

    @staticmethod
    def _stats(ep: dict) -> tuple[float, float | None]:
        return round(ep["peak"], 1), round(ep["sum_at"] / ep["n_at"], 1) if ep["n_at"] else None

    def _save(self, ep: dict, now: float) -> None:
        if ep["id"] is None:
            ep["id"] = db.episode_open(ep["kind"], int(ep["start"]), ep["threshold"], int(now))
        elif now - ep["saved"] < SAVE_EVERY:
            return
        ep["saved"] = now
        db.episode_update(ep["id"], int(now), *self._stats(ep), self._top(ep))

    def _close(self, ep: dict) -> None:
        self.open.pop(ep["kind"], None)
        if ep["id"] is None:                                    # troppo breve: non è un episodio
            return
        end = int(ep["last_above"])
        peak, avg = self._stats(ep)
        procs = self._top(ep)
        db.episode_update(ep["id"], end, peak, avg, procs, end=end)
        db.add_event("warn", "load", describe({"kind": ep["kind"], "start": int(ep["start"]), "end": end,
                                               "threshold": ep["threshold"], "peak": peak, "avg": avg, "procs": procs}), end)

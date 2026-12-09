"""Backup del database: una copia compressa e verificata a settimana, tenuta per un anno."""
import errno
import gzip
import logging
import re
import shutil
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from . import config, db, system

log = logging.getLogger("backup")

KEEP_DAYS = 366             # un anno
KEEP_MAX = 53               # una a settimana per un anno, più quella appena fatta
LAST_KEY = "backup_last"
NAME = re.compile(r"raspberry-\d{8}-\d{4}\.db\.gz")


def folder() -> Path:
    return config.BACKUP_DIR


def list_backups() -> list[dict]:
    try:
        files = [p for p in folder().iterdir() if NAME.fullmatch(p.name)]
    except OSError:
        return []
    out = [{"name": p.name, "size": p.stat().st_size, "ts": int(p.stat().st_mtime)} for p in files]
    return sorted(out, key=lambda b: b["name"], reverse=True)


def path_for(name: str) -> Path:
    """Il file di backup con quel nome, scelto tra quelli che ci sono nella cartella: il percorso non si costruisce mai
    con il testo arrivato dalla richiesta."""
    try:
        for p in folder().iterdir():
            if p.name == name and NAME.fullmatch(p.name) and p.is_file():
                return p
    except OSError:
        pass
    raise LookupError("Backup non trovato")


class CheckFailed(RuntimeError):
    """La copia del database non ha passato il controllo di integrità."""


def _why(e: BaseException) -> str:
    """Perché il backup non è riuscito, con parole nostre: il messaggio completo è nel log."""
    if isinstance(e, CheckFailed):
        text = "la copia del database non ha passato il controllo di integrità"
    elif isinstance(e, OSError) and e.errno == errno.ENOSPC:
        text = "spazio esaurito sul disco"
    elif isinstance(e, PermissionError):
        text = "permessi insufficienti sulla cartella dei backup"
    elif isinstance(e, OSError):
        text = "errore di lettura o scrittura dei file"
    elif isinstance(e, sqlite3.Error):
        text = "errore del database durante la copia"
    else:
        text = "errore imprevisto"
    return text + " (dettagli nel log della dashboard)"


def prune(now: float | None = None) -> int:
    """Toglie i backup più vecchi di un anno e quelli oltre il numero massimo (i più vecchi per primi)."""
    now = now or time.time()
    removed = 0
    for i, b in enumerate(list_backups()):
        if i >= KEEP_MAX or now - b["ts"] > KEEP_DAYS * 86400:
            try:
                (folder() / b["name"]).unlink()
                removed += 1
            except OSError:
                pass
    return removed


def run(reason: str = "settimanale") -> dict:
    """Copia consistente, controllo di integrità, compressione, pulizia dei vecchi. Esito salvato e negli Eventi."""
    t0 = time.time()
    stamp = datetime.fromtimestamp(t0, system.local_tz()).strftime("%Y%m%d-%H%M")
    name = f"raspberry-{stamp}.db.gz"
    tmp = part = None
    try:
        folder().mkdir(parents=True, exist_ok=True)
        tmp, part = folder() / f".{name}.tmp", folder() / f".{name}.part"
        db.backup_to(tmp)
        con = sqlite3.connect(str(tmp))
        try:
            check = con.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            con.close()
        if check != "ok":
            raise CheckFailed(f"la copia non è integra ({check})")
        with open(tmp, "rb") as src, gzip.open(part, "wb", compresslevel=6) as dst:
            shutil.copyfileobj(src, dst, 1024 * 1024)
        part.replace(folder() / name)
        removed = prune()
        size = (folder() / name).stat().st_size
        res = {"ok": True, "ts": int(t0), "name": name, "size": size, "kept": len(list_backups()), "removed": removed,
               "reason": reason, "seconds": round(time.time() - t0, 1)}
        db.add_event("info", "system", f"Backup {reason} del database fatto ({size // 1024} KB compresso, "
                                       f"{res['kept']} conservati{f', {removed} vecchi eliminati' if removed else ''})")
    except Exception as e:                      # niente deve fermare lo scheduler; l'errore va nel riepilogo
        log.exception("backup non riuscito")
        res = {"ok": False, "ts": int(t0), "error": _why(e), "reason": reason}
        db.add_event("crit", "system", f"Backup {reason} del database non riuscito: {res['error']}")
    finally:
        for p in (tmp, part):
            if p is not None:
                try:
                    p.unlink()
                except OSError:
                    pass
    db.set_setting(LAST_KEY, res)
    return res


def last() -> dict | None:
    return db.get_setting(LAST_KEY, None)

"""Comandi del bot Telegram e azioni dei pulsanti. Ogni funzione ritorna (testo, pulsanti)."""
import time

from . import alerts, backup, config, db, docker_api, report, system, updates

Reply = tuple[str, list]


def _pct(v) -> str:
    return "-" if v is None else f"{round(v)}%"


def _dur(s: float) -> str:
    s = int(max(0, s))
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return f"{d} g {h} h" if d else f"{h} h {m} min" if h else f"{m} min"


def _containers() -> list[dict]:
    try:
        return docker_api.list_containers(with_stats=False) if config.DOCKER_ENABLED else []
    except docker_api.DockerUnavailable:
        return []


def _problem(c: dict) -> bool:
    return c["status"] != "running" and (c.get("exit_code") or c.get("oom_killed")) or c.get("health") == "unhealthy" \
        or c["status"] == "restarting"


def _event(msg: str, level: str = "info") -> None:
    db.add_event(level, "telegram", msg)


# ------------------------------------------------------------------ comandi
def cmd_stato(_: str = "") -> Reply:
    from .collector import collector
    from .main import _check_out
    s = collector.latest or system.snapshot()
    info = system.system_info()
    lines = [f"🖥 {info['hostname']}: CPU {_pct(s.get('cpu'))} · RAM {_pct(s.get('mem'))} · "
             f"{'-' if s.get('temp') is None else str(s['temp']).replace('.', ',') + ' °C'} · disco {_pct(s.get('disk'))}",
             f"Acceso da {_dur(s.get('uptime', 0))}"]
    if collector.engine.active_list():
        lines.append("⚠️ " + "; ".join(a["message"] for a in collector.engine.active_list()))
    now = int(time.time())
    checks = [_check_out(c, now) for c in db.list_checks() if c["enabled"]]
    down = [c["name"] for c in checks if c["ok"] is False and not c["paused"]]
    mon = ("non rispondono " + ", ".join(down)) if down else "tutto raggiungibile"
    lines.append(f"🌐 Monitor: {mon}" if checks else "🌐 Monitor: nessun controllo")
    ctrs = _containers()
    if ctrs:
        stopped = [c["name"] for c in ctrs if c["status"] != "running"]
        tail = f"; fermi: {', '.join(stopped[:6])}" if stopped else ""
        lines.append(f"📦 Container: {len(ctrs) - len(stopped)}/{len(ctrs)} in esecuzione{tail}")
    n = sum(1 for p in (updates.state().get("projects") or {}).values() if p.get("available"))
    if n:
        lines.append(f"⬆️ {n} {'progetto ha' if n == 1 else 'progetti hanno'} aggiornamenti")
    return "\n".join(lines), [("📦 Container", "cmd", "container"), ("🌐 Monitor", "cmd", "monitor"),
                              ("⬆️ Aggiornamenti", "cmd", "aggiornamenti"), ("🛡 Sicurezza", "cmd", "sicurezza")]


def cmd_container(_: str = "") -> Reply:
    ctrs = _containers()
    if not ctrs:
        return "Nessun container (o Docker non raggiungibile).", []
    run = [c for c in ctrs if c["status"] == "running"]
    lines = [f"📦 {len(run)} di {len(ctrs)} in esecuzione"]
    actions = []
    for c in sorted(ctrs, key=lambda c: (not _problem(c), c["status"] == "running", c["name"])):
        if c["status"] == "running" and not _problem(c):
            continue
        why = "non sano" if c.get("health") == "unhealthy" else "in riavvio continuo" if c["status"] == "restarting" \
            else "memoria esaurita" if c.get("oom_killed") else f"fermo, codice {c['exit_code']}" if c.get("exit_code") else "fermo"
        lines.append(f"{'❌' if _problem(c) else '⏹'} {c['name']}: {why}")
        if c.get("is_self"):
            continue
        if c["status"] != "running":
            actions.append((f"▶ Avvia {c['name']}", "start", c["name"]))
        else:
            actions.append((f"↻ Riavvia {c['name']}", "restart", c["name"]))
        actions.append((f"📄 Log {c['name']}", "logs", c["name"]))
    if len(lines) == 1:
        lines.append("Tutti in esecuzione, nessun problema.")
    return "\n".join(lines), actions[:10]


def cmd_monitor(_: str = "") -> Reply:
    from .main import _check_out
    now = int(time.time())
    checks = [_check_out(c, now) for c in db.list_checks()]
    if not checks:
        return "Nessun controllo nel Monitor.", []
    lines, actions = [], []
    for c in sorted(checks, key=lambda c: (c["ok"] is not False, c["name"])):
        if not c["enabled"] or c["paused"]:
            lines.append(f"⏸ {c['name']}: in pausa")
        elif c["ok"] is False:
            lines.append(f"❌ {c['name']}: {c['err'] or 'non risponde'}")
            actions.append((f"🔎 Diagnosi {c['name']}", "chk_diag", str(c["id"])))
        elif c.get("slow"):
            lines.append(f"🐢 {c['name']}: lento, {round(c['ms'] or 0)} ms")
        else:
            lines.append(f"✅ {c['name']}" + (f" {round(c['ms'])} ms" if c.get("ms") is not None else ""))
    return "🌐 Monitor\n" + "\n".join(lines), [("🔄 Controlla tutti ora", "chk_all", "")] + actions[:8]


def cmd_aggiornamenti(_: str = "") -> Reply:
    st = updates.state()
    if not st:
        return "Aggiornamenti non ancora controllati.", [("🔄 Controlla ora", "upd_scan", "")]
    lines, actions = ["⬆️ Aggiornamenti"], []
    projs = updates.projects() if config.DOCKER_ENABLED else {}
    for name, p in sorted((st.get("projects") or {}).items()):
        if not name or not p.get("available"):
            continue
        what = []
        if (p.get("git") or {}).get("behind"):
            what.append("codice nuovo")
        if p.get("images_update"):
            what.append(f"{p['images_update']} immagini nuove")
        lines.append(f"• {name}: {', '.join(what)}")
        if projs.get(name, {}).get("updatable"):
            actions.append((f"⬆️ Aggiorna {name}", "upd_full", name))
    if len(lines) == 1:
        lines.append("Tutti i progetti sono aggiornati.")
    apt = (st.get("apt") or {}).get("count") or 0
    lines.append(f"Pacchetti del sistema da aggiornare: {apt}" if apt else "Pacchetti del sistema: aggiornati")
    lines.append(f"Ultimo controllo: {_dur(time.time() - st.get('ts', time.time()))} fa")
    return "\n".join(lines), actions[:8] + [("🔄 Controlla ora", "upd_scan", "")]


def cmd_log(arg: str = "") -> Reply:
    if not arg:
        ctrs = _containers()
        return "Di quale container? Scrivi /log nome, oppure scegli:", [(c["name"], "logs", c["name"]) for c in ctrs[:12]]
    return act_logs(arg)


def cmd_sicurezza(_: str = "") -> Reply:
    from . import netsec
    return netsec.summary_text(), []


def cmd_dischi(_: str = "") -> Reply:
    from . import disks
    return disks.summary_text(), []


def cmd_riepilogo(_: str = "") -> Reply:
    s = alerts.load_settings()
    return report.build(86400 if s.get("summary") == "daily" else 7 * 86400), []


def cmd_backup(_: str = "") -> Reply:
    r = backup.run("da Telegram")
    return (f"💾 Backup fatto: {round(r['size'] / 1024 ** 2, 1)} MB, {r['kept']} conservati." if r["ok"]
            else f"❌ Backup non riuscito: {r.get('error')}"), []


def cmd_aiuto(_: str = "") -> Reply:
    from .tgbot import COMMANDS as LIST
    return ("Comandi:\n" + "\n".join(f"/{c} – {d}" for c, d in LIST)
            + "\n/avvia, /riavvia, /ferma nome – un container\n\nSotto gli avvisi trovi anche i pulsanti per agire subito. "
              "Riavvio e spegnimento del Raspberry si fanno solo dalla dashboard."), []


CMD_NAME = {"start": "avvia", "restart": "riavvia", "stop": "ferma"}


def confirm_buttons(action: str, arg: str) -> list:
    label = confirm_label(action, arg)
    return [(f"✅ Sì, {label[0].lower() + label[1:]}", "confirm:" + action, arg), ("Annulla", "cancel", "")]


def _named(action: str):
    def fn(arg: str = "") -> Reply:
        if not arg:
            return f"Scrivi anche il nome del container, per esempio /{CMD_NAME[action]} nome", []
        if action == "start":
            return run_action("start", arg)
        return f"Confermi? {confirm_label(action, arg)}", confirm_buttons(action, arg)
    return fn


COMMANDS = {"stato": cmd_stato, "start": cmd_aiuto, "aiuto": cmd_aiuto, "help": cmd_aiuto, "container": cmd_container,
            "monitor": cmd_monitor, "aggiornamenti": cmd_aggiornamenti, "log": cmd_log, "sicurezza": cmd_sicurezza,
            "dischi": cmd_dischi, "riepilogo": cmd_riepilogo, "backup": cmd_backup,
            "avvia": _named("start"), "riavvia": _named("restart"), "ferma": _named("stop")}


# ------------------------------------------------------------------ azioni dei pulsanti
def confirm_label(action: str, arg: str) -> str:
    return {"restart": f"Riavvia {arg}", "stop": f"Ferma {arg}", "upd_full": f"Aggiorna {arg}"}.get(action, action)


def act_logs(name: str) -> Reply:
    try:
        text = docker_api.logs(name, 40)
    except (LookupError, docker_api.DockerUnavailable) as e:
        return f"❌ {e}", []
    lines = [ln.split(" ", 1)[1] if ln[:4].isdigit() and " " in ln else ln for ln in text.splitlines()]
    body = "\n".join(lines)[-3500:] or "(log vuoto)"
    return f"📄 {name}, ultime righe:\n{body}", [("↻ Aggiorna il log", "logs", name)]


def _container_action(name: str, act: str) -> Reply:
    from .collector import collector
    if act in ("stop", "restart"):
        collector.expected_stops.add(name)
    try:
        real = docker_api.action(name, act)
    except (LookupError, PermissionError, ValueError, RuntimeError, docker_api.DockerUnavailable) as e:
        collector.expected_stops.discard(name)
        return f"❌ {name}: {e}", []
    if act == "start":
        collector.expected_stops.discard(name)
    collector._last_containers = 0
    label = {"start": "avviato", "stop": "fermato", "restart": "riavviato"}[act]
    _event(f"Da Telegram: container «{real}» {label}")
    return f"✅ {real} {label}.", [("📄 Log", "logs", real)]


def run_action(action: str, arg: str) -> Reply:
    from .monitor import diagnose, monitor
    if action == "cmd":
        fn = COMMANDS.get(arg)
        return fn("") if fn else ("Comando sconosciuto.", [])
    if action in ("start", "restart", "stop"):
        return _container_action(arg, action)
    if action == "logs":
        return act_logs(arg)
    if action == "top":
        procs = system.list_processes("cpu", 8)
        rows = [f"{p['cpu']}% · {round(p['rss'] / 1024 ** 2)} MB · {p['name']} ({p['pid']})" for p in procs]
        return "Processi più attivi:\n" + "\n".join(rows), []
    if action in ("chk_run", "chk_diag", "chk_pause"):
        c = next((c for c in db.list_checks() if str(c["id"]) == arg), None)
        if not c:
            return "Controllo non trovato.", []
        if action == "chk_run":
            monitor.run_now(c["id"])
            st = monitor.state.get(c["id"]) or {}
            return (f"✅ {c['name']} risponde ({round(st.get('ms') or 0)} ms)." if st.get("ok")
                    else f"❌ {c['name']} non risponde: {st.get('err')}"), []
        if action == "chk_diag":
            d = diagnose(c)
            steps = "\n".join(f"{'✅' if s['ok'] else '❌'} {s['name']}: {s['text']}" for s in d["steps"])
            return f"🔎 {c['name']}\n{steps}\n\n{d['summary']}", []
        db.set_check_pause(c["id"], int(time.time()) + 3600)
        _event(f"Da Telegram: «{c['name']}» in manutenzione per 1 ora")
        return f"⏸ {c['name']} in manutenzione per 1 ora: niente controlli né avvisi.", []
    if action == "chk_all":
        monitor.run_all()
        return cmd_monitor()
    if action == "upd_scan":
        updates.scan_async()
        return "Controllo degli aggiornamenti avviato: ci vuole circa un minuto. Poi scrivi /aggiornamenti.", []
    if action == "upd_full":
        from .tgbot import bot
        try:
            job = updates.start_action(arg, "full")
        except (LookupError, PermissionError, RuntimeError, ValueError, docker_api.DockerUnavailable) as e:
            return f"❌ {e}", []
        bot.watch(job)
        _event(f"Da Telegram: aggiornamento di «{arg}» avviato")
        return f"⬆️ Aggiornamento di {arg} avviato. Ti scrivo quando finisce; il log completo è nella pagina Aggiornamenti.", []
    if action in ("dev_ok", "port_ok"):
        from . import netsec
        return (netsec.device_known(arg) if action == "dev_ok" else netsec.port_ack(arg)), []
    return "Azione sconosciuta.", []

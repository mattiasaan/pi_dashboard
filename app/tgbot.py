"""Bot Telegram interattivo: comandi (/stato, /container, /monitor...) e pulsanti sotto gli avvisi.

Ascolta Telegram con il «long polling» (getUpdates): nessuna porta da aprire. Risponde solo alla chat di TELEGRAM_CHAT_ID;
in un gruppo solo alle persone in TELEGRAM_ADMINS. Le azioni che fermano o cambiano qualcosa chiedono una conferma,
e riavvio e spegnimento del Raspberry restano solo nella dashboard (dove serve la password).
Ogni azione fatta da Telegram finisce negli Eventi.
"""
import logging
import secrets
import threading
import time

import httpx

from . import alerts, config, db

log = logging.getLogger("tgbot")

TOKEN_TTL = 2 * 86400            # i pulsanti valgono due giorni
MAX_TOKENS = 2000
CONFIRM = {"restart", "stop", "upd_full"}
COMMANDS = [("stato", "Come sta il Raspberry"), ("container", "Container e problemi"), ("monitor", "Controlli del Monitor"),
            ("aggiornamenti", "Progetti e pacchetti da aggiornare"), ("sicurezza", "Accessi SSH, porte, dispositivi"),
            ("dischi", "Salute e spazio dei dischi"), ("log", "Ultime righe del log di un container"),
            ("riepilogo", "Il riepilogo adesso"), ("backup", "Backup del database adesso"), ("aiuto", "Cosa so fare")]


class Conflict(Exception):
    """Un altro programma legge già gli aggiornamenti di questo bot (o c'è un webhook impostato)."""


def enabled() -> bool:
    return alerts.telegram_enabled() and config.TELEGRAM_COMMANDS and bool(alerts.load_settings().get("tg_commands", True))


def _admins() -> set[str]:
    return {x.strip() for x in config.TELEGRAM_ADMINS.split(",") if x.strip()}


def allowed(chat_id, user_id) -> bool:
    """Solo la chat configurata; in un gruppo (id negativo) solo gli amministratori indicati."""
    if str(chat_id) != str(config.TELEGRAM_CHAT).strip():
        return False
    try:
        is_group = int(chat_id) < 0
    except (TypeError, ValueError):
        return False
    return not is_group or str(user_id) in _admins()


def _short(text: str, n: int = 3900) -> str:
    return text if len(text) <= n else text[: n - 20] + "\n… (tagliato)"


class Bot:
    def __init__(self, api=None):
        self.api = api or self._http
        self.offset = 0
        self.tokens: dict[str, tuple[str, str, float]] = {}
        self.lock = threading.Lock()
        self.error: str | None = None
        self.last_ok: float | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._warned: set[str] = set()
        self.watching: set[str] = set()

    # ------------------------------------------------------------------ trasporto
    def _http(self, method: str, payload: dict, timeout: float = 15) -> object:
        r = httpx.post(f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/{method}", json=payload, timeout=timeout)
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        if r.status_code == 409:
            raise Conflict(j.get("description") or "conflitto")
        if not j.get("ok"):
            raise RuntimeError(f"Telegram: {j.get('description') or r.status_code}")
        return j.get("result")

    def send(self, text: str, actions: list | None = None, chat=None) -> None:
        payload = {"chat_id": chat or config.TELEGRAM_CHAT, "text": _short(text), "disable_web_page_preview": True}
        markup = self.markup(actions)
        if markup:
            payload["reply_markup"] = markup
        self.api("sendMessage", payload)

    # ------------------------------------------------------------------ pulsanti
    def token(self, action: str, arg: str = "") -> str:
        now = time.time()
        with self.lock:
            if len(self.tokens) > MAX_TOKENS:
                for k in [k for k, v in self.tokens.items() if v[2] < now]:
                    self.tokens.pop(k, None)
            t = secrets.token_urlsafe(9)
            self.tokens[t] = (action, str(arg), now + TOKEN_TTL)
        return t

    def markup(self, actions: list | None) -> dict | None:
        """actions: [(etichetta, azione, argomento), ...] → tastiera sotto il messaggio, due pulsanti per riga."""
        if not actions or not enabled():
            return None
        buttons = [{"text": label[:60], "callback_data": "t:" + self.token(act, arg)} for label, act, arg in actions[:12]]
        return {"inline_keyboard": [buttons[i:i + 2] for i in range(0, len(buttons), 2)]}

    # ------------------------------------------------------------------ ciclo
    def start(self) -> None:
        # parte se il bot è configurato; se i comandi sono spenti in Sistema aspetta (si possono riaccendere da lì)
        if self._thread or not (alerts.telegram_enabled() and config.TELEGRAM_COMMANDS):
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="tgbot", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        try:
            self.api("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in COMMANDS]})
        except Exception as e:                  # non essenziale: i comandi funzionano anche senza il menu
            log.info("menu dei comandi non impostato: %s", e)
        wait = 5
        while not self._stop.is_set():
            if not enabled():
                self._stop.wait(30)
                continue
            try:
                updates = self.api("getUpdates", {"offset": self.offset, "timeout": 50,
                                                  "allowed_updates": ["message", "callback_query"]}, timeout=65)
                self.error, self.last_ok, wait = None, time.time(), 5
                for u in updates or []:
                    self.offset = max(self.offset, u["update_id"] + 1)
                    try:
                        self.handle(u)
                    except Exception:
                        log.exception("comando Telegram non gestito")
            except Conflict as e:
                self.error = ("Un altro programma usa già questo bot per ricevere i messaggi (o ha un webhook): "
                              f"i comandi non funzionano finché non lo spegni. ({e})")
                self._stop.wait(120)
            except Exception as e:
                self.error = f"Telegram non raggiungibile: {e.__class__.__name__}"
                self._stop.wait(wait)
                wait = min(wait * 2, 300)

    # ------------------------------------------------------------------ messaggi in arrivo
    def handle(self, u: dict) -> None:
        if "callback_query" in u:
            q = u["callback_query"]
            chat = (q.get("message") or {}).get("chat", {}).get("id")
            if not allowed(chat, q.get("from", {}).get("id")):
                self.api("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Non autorizzato"})
                return
            self.on_button(q)
            return
        m = u.get("message") or {}
        chat, user, text = m.get("chat", {}).get("id"), m.get("from", {}).get("id"), (m.get("text") or "").strip()
        if not text.startswith("/"):
            return
        if not allowed(chat, user):
            key = f"{chat}:{user}"
            if key not in self._warned:                   # una riga negli Eventi, non una per messaggio
                self._warned.add(key)
                db.add_event("warn", "auth", f"Comando Telegram ignorato: arriva da una chat non autorizzata ({chat})")
                if str(chat) == str(config.TELEGRAM_CHAT).strip():
                    self.send("In un gruppo rispondo solo alle persone indicate in TELEGRAM_ADMINS nel .env.", chat=chat)
            return
        cmd, _, arg = text[1:].partition(" ")
        self.command(cmd.split("@", 1)[0].lower(), arg.strip())

    def command(self, cmd: str, arg: str = "") -> None:
        from . import commands
        fn = commands.COMMANDS.get(cmd)
        if not fn:
            self.send("Non conosco questo comando. Scrivi /aiuto per l'elenco.")
            return
        text, actions = fn(arg)
        self.send(text, actions)

    def on_button(self, q: dict) -> None:
        from . import commands
        data = q.get("data") or ""
        with self.lock:
            entry = self.tokens.get(data[2:]) if data.startswith("t:") else None
        if not entry or entry[2] < time.time():
            self.api("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Pulsante scaduto: usa di nuovo il comando",
                                             "show_alert": True})
            return
        action, arg, _ = entry
        if action in CONFIRM:                            # prima chiede conferma, poi esegue
            label = commands.confirm_label(action, arg)
            self.api("answerCallbackQuery", {"callback_query_id": q["id"]})
            self.send(f"Confermi? {label}", commands.confirm_buttons(action, arg))
            return
        if action.startswith("confirm:"):
            action = action.split(":", 1)[1]
        self.api("answerCallbackQuery", {"callback_query_id": q["id"], "text": "Ok" if action != "cancel" else "Annullato"})
        if action == "cancel":
            return
        text, actions = commands.run_action(action, arg)
        self.send(text, actions)

    def watch(self, job: str) -> None:
        """Un aggiornamento lanciato da Telegram: quando finisce, l'esito arriva qui."""
        self.watching.add(job)

    def jobs_done(self, records: list[dict]) -> None:
        for r in records:
            if r["name"] in self.watching:
                self.watching.discard(r["name"])
                last = next((ln for ln in reversed((r.get("log") or "").strip().splitlines()) if ln.strip()), "")
                try:
                    self.send(f"✅ {r['project']}: aggiornamento riuscito." if r["ok"]
                              else f"❌ {r['project']}: aggiornamento non riuscito (codice {r['exit_code']}).\n{last[:300]}")
                except Exception:
                    log.warning("esito dell'aggiornamento non inviato su Telegram")

    def status(self) -> dict:
        return {"enabled": enabled(), "running": bool(self._thread and self._thread.is_alive()), "error": self.error,
                "last_ok": self.last_ok, "admins": len(_admins()), "group": str(config.TELEGRAM_CHAT).strip().startswith("-")}


bot = Bot()

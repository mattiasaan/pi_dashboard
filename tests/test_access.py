"""Verifica in due passaggi con Telegram, disposizione delle pagine, diagnosi del Monitor e azioni sui progetti."""
import re
import socket

import pytest

from app import alerts, auth, db, twofa, updates
from app import monitor as mon
from tests import fake_docker
from tests.test_api import H, client  # noqa: F401  (fixture)
from tests.test_updates import host  # noqa: F401  (fixture)

SENT: list[str] = []


@pytest.fixture()
def tg(monkeypatch):
    """Un bot Telegram finto: i messaggi finiscono in SENT."""
    SENT.clear()
    monkeypatch.setattr(alerts, "telegram_enabled", lambda: True)
    monkeypatch.setattr(alerts, "send_telegram_sync", SENT.append)
    monkeypatch.setattr(alerts, "send_telegram", SENT.append)
    yield SENT


def _code() -> str:
    return re.findall(r"Raspberry: (\d{6})", SENT[-1])[0]


# ------------------------------------------------------------------ verifica in due passaggi
def test_device_name():
    ua = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
    assert twofa.device_name(ua) == "Chrome su Android"
    assert twofa.device_name("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) AppleWebKit Version/17.0 Mobile Safari/604.1") == "Safari su iPhone"
    assert twofa.device_name("") == "Browser su dispositivo"


def test_codes_expire_and_limit_tries(fresh_db, tg):
    twofa.init("chiave")
    ch = twofa.start("1.2.3.4", "Firefox/1 Windows", now=1000)
    with pytest.raises(ValueError):
        twofa.verify(ch, "000000", now=1001)
    p = twofa.verify(ch, _code(), now=1002)
    assert p["ip"] == "1.2.3.4" and p["name"] == "Firefox su Windows"
    with pytest.raises(LookupError):
        twofa.verify(ch, _code(), now=1003)                      # un codice vale una volta sola
    ch = twofa.start("1.2.3.4", "", now=2000)
    with pytest.raises(LookupError):
        twofa.verify(ch, _code(), now=2000 + twofa.CODE_TTL + 1)  # scaduto
    ch = twofa.start("1.2.3.4", "", now=3000)
    for _ in range(twofa.MAX_TRIES - 1):
        with pytest.raises(ValueError):
            twofa.verify(ch, "111111" if _code() != "111111" else "222222", now=3001)
    with pytest.raises(LookupError):
        twofa.verify(ch, "999999" if _code() != "999999" else "888888", now=3001)


def test_login_with_telegram_code_then_device_is_remembered(client, tg):
    r = client.post("/api/login", json={"password": "segreta"})
    j = r.json()
    assert r.status_code == 200 and j["twofa"] and not j.get("ok") and "pidash_session" not in r.cookies
    assert "Codice di accesso" in SENT[-1]
    assert client.get("/api/live").status_code == 401
    assert client.post("/api/login/verify", json={"challenge": j["challenge"], "code": "12"}).status_code == 401
    r = client.post("/api/login/verify", json={"challenge": j["challenge"], "code": _code(), "remember": True})
    assert r.status_code == 200 and client.get("/api/live").status_code == 200
    assert "Nuovo dispositivo autorizzato" in SENT[-1]
    # la volta dopo, dallo stesso dispositivo, basta la password
    client.cookies.delete("pidash_session")
    n = len(SENT)
    assert client.post("/api/login", json={"password": "segreta"}).json() == {"ok": True}
    assert len(SENT) == n
    devs = client.get("/api/devices").json()
    me = next(d for d in devs["devices"] if d["current"])
    assert devs["active"] and devs["days"] == 90
    # revocato: fuori subito, e al prossimo accesso serve di nuovo il codice
    assert client.delete(f"/api/devices/{me['id']}", headers=H).status_code == 200
    assert client.get("/api/live").status_code == 401
    assert client.post("/api/login", json={"password": "segreta"}).json()["twofa"]


def test_not_remembered_and_sessions_without_code(client, tg):
    j = client.post("/api/login", json={"password": "segreta"}).json()
    r = client.post("/api/login/verify", json={"challenge": j["challenge"], "code": _code(), "remember": False})
    assert r.status_code == 200 and "pidash_device" not in r.cookies
    assert client.get("/api/live").status_code == 200
    # una sessione fatta senza codice (verifica spenta) non vale più quando la verifica si accende
    old = auth.make_token("-")
    client.cookies.set("pidash_session", old)
    assert client.get("/api/live").status_code == 401


def test_without_telegram_there_is_no_second_step(client):
    assert client.post("/api/login", json={"password": "segreta"}).json() == {"ok": True}
    assert client.get("/api/devices").json()["available"] is False


def test_telegram_down_explains_how_to_get_in(client, tg, monkeypatch):
    def boom(_):
        raise RuntimeError("Telegram non raggiungibile (ConnectError)")
    monkeypatch.setattr(alerts, "send_telegram_sync", boom)
    r = client.post("/api/login", json={"password": "segreta"})
    assert r.status_code == 503 and "TWOFA=false" in r.json()["detail"]


def test_twofa_switch_in_settings(client, tg):
    j = client.post("/api/login", json={"password": "segreta"}).json()
    client.post("/api/login/verify", json={"challenge": j["challenge"], "code": _code(), "remember": False})
    client.headers.update(H)
    assert client.put("/api/settings", json={"twofa": False}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/login", json={"password": "segreta"}).json() == {"ok": True}
    client.put("/api/settings", json={"twofa": True})


# ------------------------------------------------------------------ disposizione delle pagine
def test_layout_saved_for_everyone(client):
    client.post("/api/login", json={"password": "segreta"})
    client.headers.update(H)
    body = {"page": "monitor", "order": ["g:Rete di casa", "c:3", "g:immich"], "size": {"g:Rete di casa": 2, "c:3": 1},
            "hidden": ["c:7"], "options": {"problems_first": False}}
    assert client.put("/api/layout", json=body).status_code == 200
    lay = client.get("/api/layout").json()["monitor"]
    assert lay["order"][0] == "g:Rete di casa" and lay["size"] == {"g:Rete di casa": 2, "c:3": 1}
    assert lay["hidden"] == ["c:7"] and lay["options"] == {"problems_first": False}
    assert client.put("/api/layout", json={**body, "page": "processi"}).status_code == 400
    assert client.put("/api/layout", json={**body, "size": {"x": 3}}).status_code == 400
    assert client.put("/api/layout", json={**body, "order": ["<script>"]}).status_code == 400
    assert "monitor" not in client.delete("/api/layout/monitor").json()


# ------------------------------------------------------------------ monitor: spiegazioni e diagnosi
def test_hints_for_common_errors():
    assert "DNS" in mon.hint_for("[Errno -2] Name or service not known")
    assert "in ascolto" in mon.hint_for("[Errno 111] Connection refused")
    assert "Nessuna risposta" in mon.hint_for("timeout")
    assert "certificato" in mon.hint_for("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed certificate")
    assert "proxy" in mon.hint_for("HTTP 502 (atteso 200-399)")
    assert "404" in mon.hint_for("HTTP 404 (atteso 200-399)")
    assert "token" in mon.hint_for("HTTP 401 (atteso 200-399)")
    assert "non stare bene" in mon.hint_for("status = degraded")
    assert mon.hint_for(None) is None


def test_diagnosis_open_closed_and_unknown(monkeypatch):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); s.listen(5)
    port = s.getsockname()[1]
    d = mon.diagnose({"kind": "tcp", "target": f"127.0.0.1:{port}", "opts": {"timeout": 3}})
    assert d["ok"] and [x["name"] for x in d["steps"]] == ["Indirizzo", "Connessione"]
    s.close()
    monkeypatch.setattr(mon, "_port_owner_hint", lambda p: f"La porta {p} è del container «prova», che adesso è fermo")
    d = mon.diagnose({"kind": "tcp", "target": f"127.0.0.1:{port}", "opts": {"timeout": 3}})
    assert not d["ok"] and d["steps"][-1]["name"] == "Connessione" and "«prova»" in d["summary"]
    d = mon.diagnose({"kind": "http", "target": "http://nome-che-non-esiste.invalid/health", "opts": {}})
    assert not d["ok"] and d["steps"][0]["name"] == "Indirizzo" and "DNS" in d["summary"]


def test_http_failure_keeps_the_response(monkeypatch):
    import http.server
    import threading

    class Hd(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(503); self.send_header("Content-Type", "application/json"); self.end_headers()
            self.wfile.write(b'{"status":"down","checks":{"db":"timeout"}}')

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), Hd)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        res = mon.run_check("http", f"http://127.0.0.1:{srv.server_address[1]}/health", opts={"expect_status": "200-399"})
        assert not res.ok and res.err.startswith("HTTP 503") and res.detail["status"] == 503
        assert '"db":"timeout"' in res.detail["body"]
        d = mon.diagnose({"kind": "http", "target": f"http://127.0.0.1:{srv.server_address[1]}/health", "opts": {"expect_status": "200-399"}})
        assert not d["ok"] and d["steps"][-1]["name"] == "Risposta" and "5xx" in d["summary"]
    finally:
        srv.shutdown()


# ------------------------------------------------------------------ aggiornamenti: azioni precise
def test_action_scripts():
    p = {"name": "sito", "working_dir": "/home/pi/sito", "config_files": ["/home/pi/sito/compose.yml"], "git": True,
         "owner": "pi", "home": "/home/pi"}
    assert "git fetch --prune" in updates.action_script(p, "fetch") and "HEAD..@{u}" in updates.action_script(p, "fetch")
    assert "build --pull" in updates.action_script(p, "build")
    assert "$DC -p sito -f /home/pi/sito/compose.yml restart" in updates.action_script(p, "restart")
    assert "up -d 2>&1" in updates.action_script(p, "up")
    with pytest.raises(ValueError):
        updates.action_script(p, "rm -rf")


def test_actions_are_recorded_with_their_log(fresh_db, host):
    job = updates.start_action("immich", "fetch")
    assert db.job_get(job)["ended"] is None                      # subito nell'elenco, in corso
    updates.poll_jobs()
    rec = updates.job_log(job)
    assert rec["ok"] and rec["action"] == "fetch" and rec["log"]
    assert updates.history("immich")[0]["name"] == job
    assert any("guarda le novità (git fetch) riuscito" in e["message"] for e in db.events(kind="update"))
    with pytest.raises(ValueError):
        updates.start_action("immich", "boh")
    fake_docker.STATE["containers"][2]["project"] = "pi-dashboard"
    ov = updates.overview()
    assert ov["actions"]["full"] == "Aggiornamento completo" and ov["jobs"][0]["name"] == job


def test_old_history_moves_to_the_table(fresh_db):
    db.set_setting(updates.HISTORY_KEY, [{"name": "pidash-update-x-1", "project": "x", "started": 10, "ended": 20, "ok": True,
                                          "exit_code": 0, "log": "fatto"}])
    assert updates.history()[0]["name"] == "pidash-update-x-1"
    assert db.get_setting(updates.HISTORY_KEY) == []

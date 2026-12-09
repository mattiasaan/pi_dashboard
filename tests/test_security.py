"""Difese: sessioni revocabili, limite ai tentativi per rete IPv6, richieste troppo grandi, Funnel e CGNAT."""
from fastapi.testclient import TestClient

from app import auth, config, netguard
from app.main import app
from tests import fake_docker
from tests.test_api import H, authed, client  # noqa: F401  (fixture)


def test_ipv6_attempts_count_per_network():
    auth._fails.clear()
    for i in range(auth.MAX_FAILS):
        auth.record_fail(f"2001:db8:1:2::{i + 1:x}")          # indirizzi diversi, stessa rete /64
    assert auth.too_many_fails("2001:db8:1:2::ffff")
    assert not auth.too_many_fails("2001:db8:1:3::1")          # un'altra rete
    assert not auth.too_many_fails("192.168.1.20")
    assert auth._who("::ffff:192.168.1.20") == "192.168.1.20"
    auth._fails.clear()


def test_proxied_attempts_share_a_counter():
    """Da 127.0.0.1 l'indirizzo arriva da X-Forwarded-For: cambiarlo a ogni tentativo non basta."""
    auth._fails.clear()
    for i in range(auth.PROXY_MAX):
        assert not auth.too_many_fails(f"10.9.{i}.1", proxied=True)
        auth.record_fail(f"10.9.{i}.1", proxied=True)
    assert auth.too_many_fails("10.9.200.1", proxied=True)
    assert not auth.too_many_fails("10.9.200.1", proxied=False)       # chi arriva diretto non è toccato
    auth._fails.clear()


def test_cgnat_counts_as_tailscale_only_through_tailscale():
    nets = netguard.parse_networks("tailscale,lan,loopback")
    assert netguard.tailscale_path_ok("100.101.102.103", "100.64.0.7", nets)        # verso l'IP Tailscale del Pi
    assert netguard.tailscale_path_ok("100.101.102.103", "127.0.0.1", nets)         # tramite tailscale serve
    assert not netguard.tailscale_path_ok("100.70.1.2", "192.168.1.20", nets)       # CGNAT dell'operatore, port forward
    assert netguard.tailscale_path_ok("192.168.1.30", "192.168.1.20", nets)         # LAN: non c'entra
    assert netguard.tailscale_path_ok("100.70.1.2", "192.168.1.20", None)           # ALLOWED_NETWORKS=any


def test_funnel_requests_are_refused(client):
    r = client.get("/api/health", headers={"Tailscale-Funnel-Request": "?1"})
    assert r.status_code == 403 and "Funnel" in r.json()["detail"]


def test_request_body_limit(client):
    big = b'{"password": "' + b"x" * (2 * 1024 * 1024) + b'"}'
    r = client.post("/api/login", content=big, headers={"Content-Type": "application/json"})
    assert r.status_code == 413

    def chunks():
        yield b'{"password": '
        yield b'"segreta"}'
    r = client.post("/api/login", content=chunks(), headers={"Content-Type": "application/json"})
    assert r.status_code == 411


def test_logout_needs_the_csrf_header(authed):
    assert authed.post("/api/logout", headers={"X-Requested-With": ""}).status_code == 403
    assert authed.post("/api/logout").status_code == 200


def test_revoke_all_other_sessions(monkeypatch):
    fake_docker.install(monkeypatch)
    with TestClient(app, client=("100.101.102.103", 50000)) as a, TestClient(app, client=("100.101.102.104", 50000)) as b:
        for c in (a, b):
            assert c.post("/api/login", json={"password": "segreta"}).status_code == 200
            c.headers.update(H)
        assert b.get("/api/live").status_code == 200
        assert a.post("/api/sessions/revoke").status_code == 200
        assert a.get("/api/live").status_code == 200                   # chi l'ha chiesto resta dentro
        assert b.get("/api/live").status_code == 401                   # gli altri escono subito
        assert any("Chiuse tutte le altre sessioni" in e["message"] for e in a.get("/api/events?kind=auth").json()["events"])


def test_changing_the_password_closes_every_session(authed, monkeypatch):
    assert authed.get("/api/live").status_code == 200
    monkeypatch.setattr(config, "PASSWORD", "una-password-nuova-e-lunga")
    monkeypatch.setattr(auth, "_key", None)
    assert authed.get("/api/live").status_code == 401
    monkeypatch.setattr(auth, "_key", None)


def test_weak_password_is_flagged(authed):
    assert authed.get("/api/devices").json()["weak_password"] is True              # «segreta» è corta
    assert authed.get("/api/system").json()["weak_password"] is True


# ---------------------------------------------------------------- niente dettagli interni nelle risposte (CodeQL)
def test_network_errors_are_described_with_our_words():
    import socket
    import ssl

    from app import monitor as mon
    secret = "/srv/segreto/config.yml"
    for e, key in ((ConnectionRefusedError(111, f"Connection refused {secret}"), "refused"),
                   (socket.gaierror(-2, "Name or service not known"), "dns"),
                   (TimeoutError("timed out"), "timeout"),
                   (OSError(f"qualcosa di strano in {secret}"), "other")):
        text, k = mon.describe_error(e)
        assert k == key and text == mon.ERROR_TEXT[key] and secret not in text
        assert mon.hint_for(text) == mon.HINT_TEXT.get(key)            # i suggerimenti riconoscono i nostri testi
    e = ssl.SSLCertVerificationError(1, "certificate verify failed")
    e.verify_code = 10
    assert mon.describe_error(e) == ("Certificato scaduto", "tls") and mon.hint_for("Certificato scaduto") == mon.HINT_TEXT["tls"]
    assert "in ascolto" in mon.hint_for("[Errno 111] Connection refused")     # errori salvati prima: ancora capiti


def test_closed_port_reports_our_text():
    import socket

    from app import monitor as mon
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    r = mon.run_check("tcp", f"127.0.0.1:{port}", timeout=5)
    assert not r.ok and r.err == mon.ERROR_TEXT["refused"]


def test_backup_failure_and_download_use_only_our_data(fresh_db, tmp_path, monkeypatch):
    import sqlite3

    from app import backup, db
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "bk")

    def boom(path):
        raise sqlite3.OperationalError("disk I/O error in /var/lib/segreto")
    monkeypatch.setattr(db, "backup_to", boom)
    res = backup.run("di prova")
    assert not res["ok"] and "segreto" not in res["error"] and "database" in res["error"]
    f = tmp_path / "bk" / "raspberry-20261209-0855.db.gz"
    f.write_bytes(b"x")
    assert backup.path_for(f.name) == f                                   # il file viene dall'elenco della cartella
    for bad in ("../raspberry-20261209-0855.db.gz", "raspberry-20261209-0855.db.gz/", ""):
        try:
            backup.path_for(bad)
            raise AssertionError(bad)
        except LookupError:
            pass


def test_new_session_device_comes_from_the_dashboard(fresh_db):
    from app import db, main
    assert main._trusted_device(None) == "-" and main._trusted_device("-") == "-"
    assert main._trusted_device("non-esiste-1234567890") == "-"           # «-» non vale con la verifica attiva
    s = main._trusted_device("s~abc")
    assert s.startswith("s~") and s != "s~abc"
    db.device_add("dispositivo-ricordato-1", "Chrome su Mac", "192.168.1.20", 1, 2 ** 40)
    assert main._trusted_device("dispositivo-ricordato-1") == "dispositivo-ricordato-1"


def test_updates_hide_the_docker_error_text(fresh_db, monkeypatch):
    from app import docker_api, updates

    def boom():
        raise docker_api.DockerUnavailable("Docker non raggiungibile: Error while fetching /run/segreto.sock")
    monkeypatch.setattr(updates, "projects", boom)
    monkeypatch.setattr(updates, "running_jobs", lambda: [])
    ov = updates.overview()
    assert ov["error"] == updates.DOCKER_DOWN and "segreto" not in str(ov)


def test_session_key_does_not_contain_the_password(fresh_db, monkeypatch):
    monkeypatch.setattr(auth, "_key", None)
    k1 = auth._signing_key()
    monkeypatch.setattr(auth, "_key", None)
    assert auth._signing_key() == k1                         # stessa password: le sessioni restano valide
    monkeypatch.setattr(config, "PASSWORD", "una-password-nuova-e-lunga")
    monkeypatch.setattr(auth, "_key", None)
    k2 = auth._signing_key()
    assert k2 != k1                                          # password cambiata: giro nuovo, sessioni chiuse
    assert "una-password-nuova-e-lunga" not in str(fresh_db.get_setting(auth.PW_KEY))
    monkeypatch.setattr(auth, "_key", None)

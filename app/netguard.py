"""Accesso limitato a Tailscale e/o alla rete locale: indirizzo su cui ascoltare e filtro dei client."""
import ipaddress
import time
from typing import Callable

import psutil

# Gruppi di reti con un nome, usabili in ALLOWED_NETWORKS insieme a indirizzi CIDR espliciti.
NETWORK_GROUPS = {
    # CGNAT IPv4 e ULA IPv6 di Tailscale
    "tailscale": "100.64.0.0/10,fd7a:115c:a1e0::/48",
    # reti private: casa e ufficio (IPv4 privati, link-local, IPv6 ULA e link-local)
    "lan": "10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,169.254.0.0/16,fc00::/7,fe80::/10",
    # il Pi stesso (serve anche a `tailscale serve`)
    "loopback": "127.0.0.0/8,::1/128",
}
# Predefinito: Tailscale, rete locale e il Pi stesso. Gli indirizzi pubblici (Internet) restano esclusi.
DEFAULT_ALLOWED = "tailscale,lan,loopback"
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def parse_networks(text: str) -> list | None:
    """Elenco di reti ammesse; None = nessun filtro (valore 'any')."""
    text = (text or "").strip()
    if text.lower() in ("any", "all", "*"):
        return None
    parts = []
    for p in (x.strip() for x in text.split(",")):
        parts += NETWORK_GROUPS.get(p.lower(), p).split(",") if p else []
    nets = [ipaddress.ip_network(p.strip(), strict=False) for p in parts if p.strip()]
    if not nets:
        raise ValueError("ALLOWED_NETWORKS è vuota")
    return nets


def is_allowed(client: str | None, nets: list | None) -> bool:
    if nets is None:
        return True
    try:
        ip = ipaddress.ip_address((client or "").split("%")[0])
    except ValueError:
        return False                       # host non numerico: nega
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped                # ::ffff:100.x.y.z
    return any(ip in n for n in nets if n.version == ip.version)


def tailscale_path_ok(client: str | None, server: str | None, nets: list | None) -> bool:
    """Un indirizzo 100.64.0.0/10 è di Tailscale solo se arriva davvero da Tailscale: connessione verso l'IP
    Tailscale del Pi, oppure tramite `tailscale serve` (dal Pi stesso). Lo stesso intervallo è usato dal CGNAT
    degli operatori: con un port forward sul router, i clienti dello stesso operatore sembrerebbero «Tailscale»."""
    if nets is None:
        return True
    try:
        ip = ipaddress.ip_address((client or "").split("%")[0])
        srv = ipaddress.ip_address((server or "").split("%")[0])
    except ValueError:
        return True                        # indirizzo del server sconosciuto: decide il filtro normale
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if isinstance(srv, ipaddress.IPv6Address) and srv.ipv4_mapped:
        srv = srv.ipv4_mapped
    if ip.version != 4 or ip not in _CGNAT:
        return True
    return srv.is_loopback or (srv.version == 4 and srv in _CGNAT)


def find_tailscale_ip(iface: str = "tailscale0", addrs: dict | None = None) -> str | None:
    """Indirizzo IPv4 100.x.y.z dell'interfaccia Tailscale, se presente."""
    addrs = psutil.net_if_addrs() if addrs is None else addrs
    for a in addrs.get(iface, []):
        if getattr(a.family, "name", "") == "AF_INET":
            try:
                if ipaddress.ip_address(a.address) in _CGNAT:
                    return a.address
            except ValueError:
                continue
    return None


def resolve_bind(setting: str, iface: str = "tailscale0", wait: float = 120, interval: float = 3,
                 finder: Callable[[str], str | None] = find_tailscale_ip,
                 sleep: Callable[[float], None] = time.sleep, log: Callable[[str], None] = print) -> str:
    """'tailscale' = solo IP Tailscale (attende che l'interfaccia compaia, mai ripiego su 0.0.0.0);
    'all' = 0.0.0.0; altrimenti un indirizzo IP esplicito (es. 127.0.0.1)."""
    s = (setting or "tailscale").strip().lower()
    if s in ("all", "0.0.0.0"):
        return "0.0.0.0"
    if s != "tailscale":
        ipaddress.ip_address(s)            # solleva ValueError se non è un IP
        return s
    deadline = time.monotonic() + wait
    announced = False
    while True:
        ip = finder(iface)
        if ip:
            return ip
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Interfaccia Tailscale '{iface}' non trovata: Tailscale è attivo sul Raspberry?")
        if not announced:
            log(f"[pi-dashboard] In attesa dell'interfaccia Tailscale '{iface}'…")
            announced = True
        sleep(interval)

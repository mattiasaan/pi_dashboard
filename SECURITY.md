# Sicurezza

> English: the dashboard controls Docker, so whoever logs in is effectively root on the Pi. It is meant for the LAN and
> Tailscale only, never the Internet. Use a long password, enable Telegram two-step verification, and report
> vulnerabilities privately through GitHub (Security → Report a vulnerability).

## La cosa più importante

La dashboard usa il socket di Docker, riavvia e spegne il Raspberry e aggiorna i progetti. **Chi entra nella dashboard
ha in pratica il controllo completo del Raspberry (root).** Tutte le difese qui sotto servono a far entrare solo te.

## Come è protetta

**Rete: mai da Internet**
- Ascolta solo sulle reti scelte (`BIND_ADDRESS`) e rifiuta chi non arriva da `ALLOWED_NETWORKS` (predefinito: rete di casa, Tailscale, il Pi stesso). Gli indirizzi pubblici sono sempre rifiutati, anche con un port forward sul router.
- Un indirizzo 100.64.0.0/10 vale come Tailscale solo se la connessione arriva davvero da Tailscale (verso l'IP Tailscale del Pi o tramite `tailscale serve`): lo stesso intervallo lo usa il CGNAT di molti operatori.
- Le richieste che arrivano da **Tailscale Funnel** (cioè da Internet) sono rifiutate.
- `X-Forwarded-For` conta solo se arriva da un proxy sul Pi stesso (127.0.0.1), come `tailscale serve`.

**Accesso**
- Password unica; quelle d'esempio sono rifiutate e, se manca, ne viene generata una casuale. Sotto i 12 caratteri la dashboard avvisa.
- Massimo 5 tentativi sbagliati ogni 5 minuti per indirizzo (per IPv6, per l'intera rete /64), più un limite comune per le richieste che passano da un proxy sul Pi: cambiare indirizzo a ogni tentativo non serve.
- **Verifica in due passaggi con Telegram** (con il bot configurato): la prima volta da un dispositivo nuovo serve un codice inviato su Telegram; ogni richiesta di codice ti arriva anche come avviso, quindi sai subito se qualcuno ha la tua password. I dispositivi ricordati si vedono e si revocano in Sistema → Accesso.
- Sessioni firmate (HMAC) con una chiave che dipende anche dalla password: **cambiare `DASH_PASSWORD` chiude tutte le sessioni**. In Sistema → Accesso c'è anche «Esci dagli altri dispositivi».
- Riavvio e spegnimento chiedono di nuovo la password.

**Browser**
- Content-Security-Policy rigida: niente script inline o esterni, niente frame (anche contro il clickjacking).
- Ogni operazione che cambia qualcosa richiede l'intestazione `X-Requested-With`, oltre al cookie `SameSite=Strict` e `HttpOnly`: un altro sito non può agire al posto tuo.
- Tutto quello che arriva da fuori (nomi di container e processi, log, risposte dei servizi controllati, messaggi dei commit) viene mostrato come testo, mai come HTML.

**Dati**
- Database, backup e file temporanei sono leggibili solo da root (permessi 600/700); chiave di sessione e password generata anche.
- I valori delle variabili d'ambiente dei container non vengono mai mostrati, solo i nomi.
- Le richieste troppo grandi (oltre 1 MB) sono rifiutate, anche prima del login.

**Comandi sul Raspberry**
- La dashboard non esegue mai comandi scritti da te o da altri: riavvio, spegnimento e aggiornamenti usano comandi fissi, con cartelle e nomi presi da Docker e messi tra virgolette.
- I controlli periodici (aggiornamenti, Tailscale) leggono soltanto. Niente si installa o si aggiorna da solo: solo quando premi tu un pulsante.

**Bot Telegram**
- Risponde solo alla chat di `TELEGRAM_CHAT_ID`; in un gruppo solo agli utenti in `TELEGRAM_ADMINS`. I messaggi da altre chat sono ignorati e annotati negli Eventi.
- Può avviare, fermare e riavviare container, aggiornare un progetto, mettere in manutenzione un controllo e mostrare i log. Fermare, riavviare e aggiornare chiedono conferma. **Riavvio e spegnimento del Raspberry non si possono fare da Telegram.** Ogni azione finisce negli Eventi (origine «Telegram»).
- Chi entra nel tuo account Telegram può quindi gestire i container: proteggilo con la verifica in due passaggi di Telegram. Se non ti serve, `TELEGRAM_COMMANDS=false` lascia solo gli avvisi.
- I log dei container mandati in chat passano dai server di Telegram: evita di chiederli per container che scrivono password nei log.

**Sicurezza della rete**
- La pagina Sicurezza legge i registri degli accessi del Raspberry in sola lettura e manda solo pacchetti UDP vuoti nella rete di casa per vedere chi c'è: niente scansioni di porte su altri dispositivi.

## Cosa resta a te

- **Password lunga** (almeno 12 caratteri, meglio una frase) e **Telegram configurato**, così c'è anche il codice.
- **HTTPS**: in LAN la dashboard va in HTTP semplice, e su una rete Wi-Fi di cui non ti fidi il cookie si può intercettare. Meglio usare `tailscale serve` (HTTPS) e `COOKIE_SECURE=true`.
- **Mai** `tailscale funnel` né port forward verso la dashboard.
- Restringi se puoi: `ALLOWED_NETWORKS=tailscale,loopback` e `BIND_ADDRESS=tailscale` se ti basta Tailscale.
- Spegni quello che non usi: `POWER_ENABLED=false`, `PROJECT_UPDATES=false`, `DOCKER_ENABLED=false`, `TELEGRAM_COMMANDS=false`.
- «Aggiorna tutto» installa quello che c'è nel tuo repository e nei registri: proteggi l'account GitHub (o simili) con la verifica in due passaggi.
- Tieni aggiornata la dashboard e il Raspberry (la pagina Aggiornamenti ti dice cosa c'è).
- Se temi che qualcuno sia entrato: cambia `DASH_PASSWORD`, revoca i dispositivi che non riconosci, guarda gli Eventi (origine «Accessi»).

## Limiti noti

- Chi è già root sul Raspberry, o può usare Docker, ha comunque accesso a tutto: la dashboard non lo può impedire.
- Una sessione rubata vale fino alla scadenza (7 giorni, `SESSION_HOURS`), a meno che tu la chiuda con «Esci dagli altri dispositivi» (Sistema → Accesso) o cambiando la password.
- Una sola password, niente utenti separati.

## Segnalare un problema

Se trovi una vulnerabilità non aprire una issue pubblica: usa **Security → Report a vulnerability** nella pagina GitHub del progetto, con i passi per riprodurla.

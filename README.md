# Pi Dashboard

A dark, minimal web dashboard for your Raspberry Pi, in a single Docker container. Live metrics, history stored in SQLite, Docker container control, process management and an uptime-robot style monitor for your own services. Reachable from your **local network and through Tailscale**, never from the Internet, and it can be restricted to Tailscale only.

> Italiano: see [README.it.md](README.it.md). The interface itself is currently in Italian only (see [Known limits](#known-limits)).

## Features

- **Overview**: CPU total and per core, memory and swap, temperature, frequency, disk, network, disk I/O, load average. Live every 2 seconds, with sparklines.
- **History**: 1 hour to 30 days of CPU, memory, temperature, fan speed, network, I/O, load, frequency and disk, with average / min / max and CSV export. Gaps (Pi switched off) show as gaps, not as fake lines. Every chart opens **full screen**, where other measures can be **overlaid** (CPU, temperature and fan together, for example), each on its own scale.
- **Load episodes** (in History): when CPU or memory stay above 85 % for at least 10 minutes the dashboard records start, end, average, peak and the processes behind it (CPU in cores, memory, command, container or systemd service). Episodes show as orange bands on the charts and are also logged in Events; one cut short by a reboot (out of memory, for example) is kept. Thresholds and duration are set in **System → Avvisi**; kept for 90 days.
- **CPU and memory per container** (in History): the busiest containers over time, every minute for 48 hours and as hourly averages for 30 days.
- **Processes**: search, sort, group by name, details (command, user, memory, open files, listening ports), terminate / kill / pause / resume. PID 1 and the dashboard itself are protected.
- **Docker**: every container including stopped ones, grouped by Compose project; start, stop, restart, **remove** (stopped ones only, like `docker rm`), bulk actions, details, live logs, per-container **auto-restart**.
- **Containers**: card or compact **list** view, **collapsible** projects with CPU and RAM totals, only the main action (Start or Restart) and the log in sight, everything else in the **⋯** menu.
- **Updates** (own page): every 6 hours it checks, without downloading anything, for newer images in the registry, new commits in each Compose project's git repository, and `apt` upgrades. Each project has precise actions run on the Pi in the project folder, as over SSH: **News** (`git fetch` and the incoming commits), **git pull**, **Pull images**, **Rebuild**, **Apply and restart** (`up -d`), **Restart** and **Update all**. Every action is listed under *Activity* with its log, live and afterwards (90 days). Git runs as the folder's owner, with their SSH keys. It also works for the dashboard itself.
- **Custom pages**: on Overview, History and Monitor, **Customize** lets you reorder cards (drag them or use the arrows), make them **2x1** wide and hide the ones you do not need. The layout is stored on the Pi and is the same on every device.
- **Ports and links**: every port in use on the Pi, grouped by project, with what uses it (container, systemd service, program) and where it can be reached from (every network, Tailscale only, the Pi only); Tailscale Serve and Funnel links; conflict warnings; a free-port finder; names, notes, reserved ports and links you add by hand. See [below](#ports-and-links).
- **Monitor** (uptime-robot style): see [below](#monitor).
- **Alerts**: temperature, CPU, memory, disk, under-voltage, throttling, containers that stop or become unhealthy, monitor checks that fail or become slow. In the dashboard, by Telegram and/or a generic webhook (ntfy, Discord, Slack, Home Assistant). Each alert fires only after the condition lasts, and reports when it clears.
- **System**, in four parts: **Raspberry** (model, OS, power status, fan speed on the Pi 5, network interfaces, reboot and shutdown with the password asked again), **Avvisi** (thresholds and channels, load episodes, summary and quiet hours, Telegram bot), **Backup** (weekly backup and database download) and **Accesso** (two-step verification, remembered devices, sessions). A part opens directly from its address, for example `/#sistema/avvisi`.
- **Summary, quiet hours and backup** (in System → Avvisi and System → Backup): a daily or weekly summary on Telegram (and the webhook) at the time you choose, with system, Monitor, episodes, alerts, containers, updates and the backup result. During quiet hours only critical alerts go out; the others arrive in one message when they end. Every week, 5 minutes before the summary, a compressed and verified copy of the database goes to `data/backups`; backups are kept for a year. Times follow the Pi's time zone.
- **Telegram bot**: besides alerts, the bot answers `/stato`, `/container`, `/monitor`, `/aggiornamenti`, `/sicurezza`, `/dischi`, `/log name`, `/riepilogo`, `/backup`, `/avvia`, `/riavvia`, `/ferma name`. Alerts come with buttons to act at once (start or restart the container, logs, check again, diagnose, one-hour maintenance, update the project). Stop, restart and update ask for confirmation; reboot and shutdown stay in the dashboard. It only answers your chat (in a group only `TELEGRAM_ADMINS`), every action is logged in Events, and no port needs to be opened (long polling).
- **Security** (own page): successful and failed SSH logins (from the Pi's own logs: `auth.log`, or `btmp` and `wtmp`/`wtmpdb`), ports open to the network, and devices on the home network (a light scan every 15 minutes, with your own names). Alerts for an SSH login from a never-seen address, 10 failed attempts in 15 minutes, a new port open to the network and a new device.
- **Disks** (own page): HDD and SSD health from SMART once a day (reallocated or pending sectors, USB cable errors, temperature, power-on hours, SSD wear; a sleeping disk is not woken up), SD card details, how much each disk writes per day, alerts when a disk turns read-only or has filesystem errors. A "full in N days" forecast for the system disk. Plus who uses the space: per project, container files, volumes, mounted folders and images, with last week's growth and unused volumes; Docker disk usage and a safe prune (never touches containers or volumes).
- **Access**: password and, when the Telegram bot is configured, **two-step verification**: the first login from a new device needs a code sent to Telegram; the device is then remembered for 90 days (`TWOFA_REMEMBER_DAYS`). Remembered devices are listed in **System → Accesso** and can be revoked (they are logged out at once).
- **Any screen**: phone (bottom bar), tablet (icon rail), desktop (sidebar). A kiosk mode (`/#schermo`) for a wall tablet that keeps the screen awake. Installable as an app (needs HTTPS).

## Supported hardware

| Model | OS | Status |
|---|---|---|
| Raspberry Pi 5, 500, CM5 | 64-bit | Supported. Temperature, frequency, power status, fan speed (Active Cooler). |
| Raspberry Pi 4, 400, CM4 | 64-bit or 32-bit | Supported. |
| Raspberry Pi 3 B, 3 B+, 3 A+, CM3, Zero 2 W | 64-bit or 32-bit | Supported. 32-bit builds compile one dependency (psutil), the first build takes a few minutes. |
| Raspberry Pi 2 | 32-bit | Supported (armv7), same note as above. |
| Raspberry Pi 1, Zero, Zero W | | **Not supported**: ARMv6 has no `python:3.12` image and no wheels for the dependencies. |
| Other Linux machines (x86-64, other ARM boards) | | Work for everything except Pi-specific readings (power status, fan). Handy to try it out. |

How the Pi-specific readings work, so you know what to expect on your model:

- **Temperature and frequency** come from `/sys/class/thermal` and `cpufreq`, present on every model.
- **Power status** (under-voltage, throttling, now and since boot) comes from the firmware's `get_throttled`: `vcgencmd` if installed, otherwise the sysfs file. If the kernel does not expose it, the dashboard falls back to the `rpi_volt` hwmon driver, which reports **under-voltage right now** only (you get a note saying the rest is unavailable).
- **Fan** (Pi 5 Active Cooler or any PWM fan with a hwmon driver): RPM and percentage, shown only when present.
- **Container memory**: Docker only reports it when the memory cgroup controller is on (when it is off, `docker info` warns "No memory limit support" and `docker stats` shows 0B). Then the dashboard estimates it by adding up the memory of each container's processes and marks it with "~". For exact values add `cgroup_enable=memory cgroup_memory=1` at the end of the single line in `/boot/firmware/cmdline.txt` (`/boot/cmdline.txt` on older releases) and reboot.
- Pi 3 B+ and later reduce their clock when they get hot, and the thresholds differ by model. The dashboard warns at 75 °C and 82 °C by default and also alerts on the firmware's throttling flag. Adjust the thresholds in **System → Avvisi** for your board and cooling.

Verification status: the code is covered by tests that run without a Pi (sysfs paths and the Docker client are simulated). The dependencies were checked to have ready-made packages for arm64 and, except psutil, for armv7 (psutil is compiled from source there by the Dockerfile; that path has not been run). The included CI workflow builds the image for amd64, arm64 and armv7. It has **not** been tried on real Raspberry Pi hardware by the author. If something looks wrong on yours, open an issue with the output of `cat /proc/device-tree/model; uname -m`.

Resource use, measured on an x86-64 machine (not on a Pi): about 90 MB of RAM and 0.3 % of one core when idle. Container statistics are read in "one-shot" mode, which avoids a 1 to 2 second wait per container, so many containers stay cheap on slower boards like the Pi 3.

## Install

Requirements: Docker with the Compose plugin (`docker compose version`) and **Tailscale** connected on the Pi and on the devices you will open the dashboard from.

```bash
git clone https://github.com/OWNER/pi-dashboard.git && cd pi-dashboard
cp .env.example .env
nano .env                      # set DASH_PASSWORD
docker compose up -d --build
```

Or use the published image instead of building: in `docker-compose.yml` replace `build: .` with `image: ghcr.io/OWNER/pi-dashboard:latest` (arm64, armv7 and amd64) and run `docker compose up -d`. Keep `SELF_IMAGE` equal to that image name.

With Tailscale on your phone or computer open `http://<tailscale-ip-of-the-pi>:8080` (`tailscale ip -4` on the Pi) or `http://<pi-name>:8080` with MagicDNS. From your local network just open `http://<lan-ip-of-the-pi>:8080` (for example `http://192.168.1.20:8080`, see `hostname -I`) or `http://raspberrypi.local:8080`, no Tailscale needed. Tailscale stays optional: it is what you use when you are away from home.

If `DASH_PASSWORD` is empty or still an example value (`changeme`...), a random password is generated and saved in `data/.password` (readable only by root, **never written to the log**) and stays the same across restarts. Read it with `docker compose exec pi-dashboard cat /data/.password`, or better, set your own in `.env`.

Update: `git pull && docker compose up -d --build`. Your data in `./data` is kept.

### Who can connect

Two independent layers decide it:

1. **Listen address** (`BIND_ADDRESS`). `all` (default) listens on every interface, so both the LAN and Tailscale work. `tailscale` binds only to the `tailscale0` address (`100.x.y.z`), `127.0.0.1` only to the Pi itself.
2. **Client filter** (`ALLOWED_NETWORKS`). Every request is rejected with 403 unless it comes from an allowed network. The default is `tailscale,lan,loopback`: Tailscale, private networks (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`, link-local) and the Pi itself. Public addresses are refused, so the dashboard still does not answer from the Internet even if your router forwards the port by mistake.

| You want | `.env` |
|---|---|
| LAN and Tailscale (default) | nothing to set |
| **Tailscale only** | `BIND_ADDRESS=tailscale` and `ALLOWED_NETWORKS=tailscale,loopback` |
| Only one LAN | `ALLOWED_NETWORKS=192.168.1.0/24,loopback` (names and CIDR networks can be mixed) |
| Tailscale only with HTTPS | `BIND_ADDRESS=127.0.0.1`, `COOKIE_SECURE=true`, then `tailscale serve` (below) |

With `BIND_ADDRESS=tailscale`, if Tailscale is not up yet at boot the dashboard waits up to 2 minutes for the interface, then exits (Docker restarts it). It never falls back to the LAN.

**Plain HTTP on the LAN is not encrypted.** Inside Tailscale the traffic is already encrypted by WireGuard, but on your LAN the password and the session cookie travel in clear text, so anyone on the same Wi-Fi could read them. Fine on a home network you trust, not on a shared or guest network: there, use Tailscale only, or HTTPS (below). Keep `COOKIE_SECURE=false` while you use plain HTTP, otherwise login does not work. Optionally also restrict the port with the firewall, for example `sudo ufw allow from 192.168.1.0/24 to any port 8080 proto tcp`.

**Optional HTTPS** (needed to install it as an app): Tailscale can put a valid certificate in front, still only inside your tailnet. First check what you already publish with `tailscale serve status`, because a second `serve` on the same port and path overwrites the first. Use a different HTTPS port (443, 8443 or 10000):

```bash
# .env
BIND_ADDRESS=127.0.0.1
COOKIE_SECURE=true

docker compose up -d
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8080
```

It is then at `https://<pi-name>.<tailnet>.ts.net:8443`. Do not publish it under a sub-path (it uses absolute paths) and never use `tailscale funnel`.

## Monitor

Add checks for your other projects and get alerted when they stop answering, and when they are back.

| Type | What it checks |
|---|---|
| **Health endpoint (JSON)** | An HTTP(S) URL such as `https://api.example.com/health`. Up when the status code is accepted **and** a JSON field has the expected value. Default field `status`, accepted values `ok`, `up`, `healthy`, `pass`, `true`... or your own value. Dotted paths work (`checks.database.status`). |
| **Web page** | An HTTP(S) URL. Up when the status code is accepted and, optionally, the body contains a keyword. |
| **TCP port** | `host:port`. Up when the connection opens. |

Options (under *Advanced options*): accepted status codes (default `200-399`, for example `200,204` or `200-299`), GET or HEAD, custom headers (one per line, for tokens), timeout (1 to 30 s), number of failures in a row before an alert (1 to 5), TLS certificate verification, warning when the certificate expires within N days, and showing the check on the public status page. Intervals from 15 seconds to 1 hour, up to 50 checks.

- After a failure the check is repeated after 30 seconds instead of waiting the full interval, so a real outage is confirmed quickly and a blip is dismissed quickly.
- Each check keeps response time, uptime over 24 hours and 7 days, and a list of incidents (start, duration, error) for 90 days. Click a check for the chart.
- An alert is sent when it goes down and another with the downtime when it recovers.
- **Projects**: give the checks of one of your sites (API, page, database) the same project and they are shown together with the project status on top. *With problems* and *Paused* filters, search, problems always first.
- **Slow**: with a threshold in milliseconds the check becomes "slow" when responses stay above it as many times in a row as the failures that trigger an alert; one alert when that happens, one when it is fast again.
- **Maintenance**: during an update pause a check, or a whole project, for 15 minutes, 1, 4 or 24 hours. No checks, no alerts, no incidents; it resumes by itself (or with *Resume*). The status page shows "maintenance".
- **Muted alerts** per check: still logged in Events, not sent to Telegram or the webhook.
- *Check all now*, and *Duplicate* in the detail view to create similar checks quickly.
- **Clear errors**: when a check fails, the detail view shows what kind of error it is (name not found, connection refused, expired certificate…), a plain explanation of what it may be and what the service answered (the JSON of a health endpoint). The full technical message stays in the dashboard log (`docker logs pi-dashboard`). **Diagnose** checks name resolution, the port, the certificate and the response step by step, stops where the problem is and says what to check; for a service on the Pi it also tells you if the container using that port is stopped.

**Status page** (optional). With `STATUS_PAGE=true`, `/status` shows a read-only page with the checks marked as public: name, state, uptime, a small history. No login, no addresses. It is still reachable only from `ALLOWED_NETWORKS`.

**Webhook.** `WEBHOOK_URL` receives every warning and critical alert plus Monitor and alert recoveries. `WEBHOOK_FORMAT=json` posts `{"level","kind","message","ts","text","content"}` (`text` for Slack-style hooks, `content` for Discord). `WEBHOOK_FORMAT=text` posts the plain message, ideal for [ntfy](https://ntfy.sh) (`https://ntfy.sh/your-topic`).

## Ports and links

One page to see which ports your projects use on the Pi and which Tailscale addresses reach them. Three views: by project, a table of every port, Tailscale.

**Detected automatically**
- Listening TCP ports and open UDP ports, from `/proc/net` (the dashboard shares the host network, so it sees them all). Short-lived high UDP ports are left out; system ports (SSH, DNS, mDNS, Tailscale...) are behind a switch.
- What uses each port: the container (host-network ones too), the systemd service or the program, with its user. Ports published by stopped containers are listed as "stopped", so you know they are taken.
- Where it can be reached from: every network, LAN only, Tailscale only, or the Pi only.
- The project: the container's Compose project, otherwise the service or program name.
- Tailscale **Serve** and **Funnel** links of the Pi (from the `tailscaled` socket) and of containers running the `tailscale/tailscale` image (by running `tailscale serve status --json` inside them), with the local port they lead to and the containers sharing their network. All read-only: the dashboard never changes the Tailscale configuration.
- Warnings: a stopped container that cannot start again because its port is taken, several stopped containers on the same port, a port reserved for one project but used by another, a Tailscale link pointing at a port nothing listens on.

**Added by you** (tap the port number or *Edit*): project name, a note, the link to open, ports reserved for projects not running yet, Tailscale links of other devices or that the dashboard cannot read, entries to hide. They are stored in the database and stay when the service is off. **Find a free port** suggests a port that is not in use, not reserved and not already the target of a Tailscale link; any port or link becomes a **Monitor** check in one tap.

**Permissions.** To know which host process owns a port the dashboard reads `/proc/<pid>/fd`, which the kernel allows only with `SYS_PTRACE`: that is why `docker-compose.yml` has `cap_add: [SYS_PTRACE]`. You can remove it: ports are still listed and container ports are still recognised through Docker, but host services and programs show as "Processo di root". Where AppArmor is enforcing (Ubuntu for example; usually off on Raspberry Pi OS) you may also need `security_opt: [apparmor:unconfined]`: the page tells you which one is missing.

## Configuration

Everything is set in `.env`. After a change run `docker compose up -d`.

| Variable | Default | Description |
|---|---|---|
| `DASH_PASSWORD` | random | Login password. Placeholder values are refused. |
| `PORT` | `8080` | Port (the container uses the host network). |
| `BIND_ADDRESS` | `all` | Where it listens: `all` (LAN and Tailscale), `tailscale` (only the Tailscale address), `127.0.0.1` (only the Pi, for `tailscale serve`) or a specific IP. |
| `TAILSCALE_INTERFACE` | `tailscale0` | Name of the Tailscale interface. |
| `BIND_WAIT_SECONDS` | `120` | How long to wait for Tailscale at startup (only with `BIND_ADDRESS=tailscale`). |
| `ALLOWED_NETWORKS` | `tailscale,lan,loopback` | Networks allowed to connect, comma separated. Names (`tailscale`, `lan`, `loopback`) and CIDR networks (`192.168.1.0/24`) can be mixed. `any` disables the filter. |
| `RETENTION_DAYS` | `30` | Days of history and events to keep. |
| `COOKIE_SECURE` | `false` | Set `true` behind HTTPS. |
| `SESSION_HOURS` | `168` | Login session length. |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | empty | Telegram alerts. |
| `WEBHOOK_URL`, `WEBHOOK_FORMAT` | empty, `json` | Generic webhook for alerts. |
| `STATUS_PAGE`, `STATUS_TITLE` | `false` | Public (tailnet-only) status page at `/status`. |
| `UPDATES_SCAN_HOURS` | `6` | How often to look for updates (`0` = never, only on demand). |
| `PROJECT_UPDATES` | `true` | `false` removes the button that updates a project. |
| `BACKUP_DIR` | `data/backups` | Where weekly backups go, as a path inside the container (mount another disk as a volume to use it). |
| `TWOFA` | `true` | Two-step verification with Telegram (only when the bot is configured). `false` turns it off completely. |
| `TWOFA_REMEMBER_DAYS` | `90` | How many days a device stays remembered after the code. |
| `TELEGRAM_COMMANDS` | `true` | Commands and buttons from the Telegram bot. `false` keeps alerts only. |
| `TELEGRAM_ADMINS` | empty | When `TELEGRAM_CHAT_ID` is a group: numeric ids of who may send commands, comma separated. |
| `TAILSCALE_SOCKET` | automatic | `tailscaled` socket used to read Serve and Funnel, as a path inside the container. Empty: `/host/run/tailscale/tailscaled.sock`. |
| `TAILSCALE_SIDECARS` | `true` | Also read Serve and Funnel from `tailscale/tailscale` containers. |
| `DOCKER_ENABLED` | `true` | `false` turns off container management. |
| `POWER_ENABLED` | `true` | `false` turns off reboot and shutdown. |
| `LIVE_INTERVAL`, `SAMPLE_INTERVAL` | `2`, `10` | Seconds between live updates and between database samples. |
| `RAW_RETENTION_HOURS` | `6` | Hours of 10-second samples before only 1-minute averages remain. |
| `SELF_IMAGE`, `SELF_CONTAINER_NAME` | `pi-dashboard:latest`, `pi-dashboard` | Image and container name (used by reboot/shutdown and to avoid stopping itself). |
| `DATA_DIR`, `HOST_ROOT` | `/data`, `/host` | Data folder and read-only host mount inside the container. |

Alert thresholds are changed in **System → Avvisi** and stored in the database. Defaults: temperature 75 °C (warning) and 82 °C (critical), CPU above 90 % for 120 s, memory above 90 %, disk above 90 %.

## How it works

```
Browser ── HTTP ──> FastAPI (one process, one worker)
                      ├─ REST API /api/*   (login required)
                      ├─ static files      (HTML, CSS, JS, Chart.js, font: bundled, no CDN)
                      ├─ thread "collector"  every 2 s metrics, 10 s samples, 1 min rollups, alerts, containers
                      └─ thread "monitor"    reachability checks
```

`docker-compose.yml` gives the container: `network_mode: host` and `pid: host` (to see the real interfaces and processes), `/:/host:ro` (read-only host filesystem for disk and system info), `/var/run/docker.sock` (container management), `./data:/data` (database and session key), `cap_add: [SYS_PTRACE]` (to identify processes in **Ports and links**).

Reboot and shutdown: the container is not privileged. It asks Docker to run a short-lived helper container from the same image, with the permissions to enter PID 1's namespaces and run `systemctl reboot` or `poweroff`.

Data (`./data/metrics.db`, SQLite in WAL mode): 10-second samples for 6 hours, 1-minute averages for 30 days, events for 30 days (they can be deleted from **Events**, all or only the filtered ones), settings forever, monitor results for 7 days, incidents and load episodes for 90 days. About 5 MB for 30 days, few writes to the SD card. Back up by copying the file, or download it from **System → Backup**.

## Security

Docker socket access is root on the host. Read [SECURITY.md](SECURITY.md) before exposing anything. In short: long password, LAN and Tailscale only (or Tailscale only), never on the Internet, no plain HTTP on a network you do not trust, strict Content-Security-Policy, CSRF header on every write, password again for reboot and shutdown, login rate limit (per /64 network for IPv6), Telegram two-step verification, all sessions closed by changing the password or with "log out everywhere else", Tailscale Funnel requests refused, database and backups readable by root only. Use `POWER_ENABLED=false`, `PROJECT_UPDATES=false` and `DOCKER_ENABLED=false` if you do not need those features.

## API

All `/api/*` routes need the login cookie, except `/api/login`, `/api/health` and `/api/status`. Writes need the header `X-Requested-With: pi-dashboard`.

| Route | Purpose |
|---|---|
| `POST /api/login`, `POST /api/login/verify`, `POST /api/login/resend`, `POST /api/logout`, `GET /api/health` | Session (with the Telegram code when two-step verification is on), health check |
| `GET /api/devices`, `DELETE /api/devices/{id}` | Remembered devices, revoke |
| `GET /api/security`, `POST /api/security/scan`, `PUT/DELETE /api/security/devices/{mac}`, `POST /api/security/ports/ack` | SSH logins, open ports, home network devices |
| `GET /api/disks`, `POST /api/disks/smart`, `POST /api/disks/space` | Disk health and space, check now |
| `GET /api/telegram` | Telegram bot status |
| `GET /api/layout`, `PUT /api/layout`, `DELETE /api/layout/{page}` | Page layout (order, 2x1 size, hidden cards) |
| `POST /api/checks/{id}/diagnose` | Step-by-step diagnosis of a check (DNS, connection, certificate, response) |
| `GET /api/live`, `GET /api/history?range=15m\|1h\|6h\|24h\|7d\|30d`, `GET /api/system` | Metrics, history, device info |
| `GET /api/processes`, `GET /api/processes/{pid}`, `POST /api/processes/{pid}/signal` | Processes |
| `GET /api/containers`, `POST /api/containers/{name}/{start\|stop\|restart\|remove}`, `POST /api/containers-bulk` (start, stop, restart, remove) | Containers |
| `PUT /api/containers/{name}/autorestart`, `GET /api/containers/{name}/details`, `GET /api/containers/{name}/logs` | Container extras |
| `GET /api/docker/usage`, `POST /api/docker/prune` | Docker disk usage and prune |
| `GET /api/checks`, `POST /api/checks` | List and create monitor checks |
| `GET /api/checks/{id}`, `PUT /api/checks/{id}`, `DELETE /api/checks/{id}` | Detail (chart, incidents), edit, delete |
| `POST /api/checks/{id}/enabled`, `POST /api/checks/{id}/run` | Pause, run now |
| `POST /api/checks-run`, `POST /api/checks-pause` (`{"ids": [1, 2], "minutes": 60}`, `0` resumes) | Run all now, maintenance |
| `GET /api/status`, `GET /status` | Public status page (only with `STATUS_PAGE=true`) |
| `GET /api/ports?refresh=1`, `PUT /api/ports/user`, `DELETE /api/ports/user?key=port:tcp/8080` | Ports and Tailscale links, your names, notes and reservations |
| `GET /api/episodes?range=24h`, `GET /api/history/containers?range=24h` | Load episodes, CPU and memory per container |
| `GET /api/updates`, `POST /api/updates/scan`, `POST /api/updates/projects/{name}` (`{"git":true,"images":true,"build":true}`), `GET /api/updates/jobs/{job}` | Updates: status, check now, update a project, live log |
| `GET /api/schedule`, `POST /api/summary/send`, `POST /api/backups`, `GET /api/backups/{name}` | Summary and backup schedule, send now, back up now, download |
| `GET /api/events`, `DELETE /api/events?level=&kind=`, `GET/PUT /api/settings`, `POST /api/settings/test-telegram`, `POST /api/settings/test-webhook` | Events, thresholds, notification tests |
| `POST /api/power` | Reboot or shutdown (password in the body) |
| `GET /api/db/download` | Consistent copy of the database |

Creating a check, for example:

```bash
curl -b cookies.txt -H 'X-Requested-With: pi-dashboard' -H 'Content-Type: application/json' \
  -d '{"name":"My API","kind":"http","target":"https://api.example.com/health","interval":60,
       "options":{"json_path":"status","expect_status":"200-299","retries":2,"public":true}}' \
  http://<pi>:8080/api/checks
```

## Development

Python 3.11 or newer, any OS:

```bash
pip install -r requirements-dev.txt
ruff check . && pytest                       # 161 tests, no Pi or Docker needed

DASH_PASSWORD=test DATA_DIR=./data PORT=8099 python -m tests.dev_server   # sample data + fake Docker
```

The frontend is plain JavaScript with no build step. See [CONTRIBUTING.md](CONTRIBUTING.md). Layout:

```
app/            main.py (routes), collector.py, episodes.py, twofa.py, tgbot.py, commands.py, netsec.py, disks.py, scheduler.py, updates.py, report.py, backup.py, monitor.py, alerts.py, docker_api.py, system.py, ports.py,
                db.py, auth.py, netguard.py, config.py, static/ (HTML, CSS, JS, vendored Chart.js and font)
tests/          pytest suite, fake Docker, dev server with sample data
.github/        CI (tests, lint, multi-arch image build), release workflow, issue and PR templates
```

## Troubleshooting

- **Page does not open.** `docker compose ps` and `docker compose logs`. On the LAN use the Pi's LAN address (`hostname -I`); away from home use the Tailscale address and check Tailscale is on. If you set `BIND_ADDRESS=tailscale` or `127.0.0.1`, the LAN address does not answer by design.
- **"Tailscale interface not found" in the log.** Tailscale is not up on the Pi: `sudo tailscale up`, then `docker compose restart`. Another interface name goes in `TAILSCALE_INTERFACE`.
- **403 "access not allowed from this network".** The request comes from an address that is not in `ALLOWED_NETWORKS`. Behind a reverse proxy on another host, or on an unusual LAN range, add that address or network to `ALLOWED_NETWORKS`.
- **"Docker not available".** Check the `/var/run/docker.sock` volume and `DOCKER_ENABLED`.
- **Reboot or shutdown do nothing.** `SELF_IMAGE` must match the real image name (`docker images`).
- **A container I deleted is still in the list, stopped.** The list comes straight from Docker, so it still exists there: `docker compose down` does not remove containers that are not in that compose file or belong to another project (add `--remove-orphans`). Use the **Remove** button on its card (or **Remove stopped** on its project); it removes the container like `docker rm`, never volumes or images, and also forgets its auto-restart setting.
- **A container I stopped from the terminal keeps coming back.** It has auto-restart on, and the dashboard restarts what it did not stop itself. Stop it from the dashboard or turn the switch off.
- **Ports and links: many ports show "Processo di root".** `SYS_PTRACE` is missing or AppArmor blocks it: the page says which (see [Ports and links](#ports-and-links)), then `docker compose up -d`.
- **Ports and links: no Tailscale links.** Tailscale must run on the Pi (`tailscale status`). The dashboard reads its socket through the `/:/host` volume; if `tailscaled` uses another path, put it in `TAILSCALE_SOCKET` with `/host` in front. Tailscale containers need `DOCKER_ENABLED=true`.
- **Container memory starts with "~".** It is an estimate: the memory cgroup is off and Docker does not report it (see [Supported hardware](#supported-hardware) to turn it on).
- **No "Install app".** It needs HTTPS (the `tailscale serve` variant).
- **Login works on Tailscale but not on the LAN (or the reverse).** With `COOKIE_SECURE=true` the browser only keeps the cookie over HTTPS, so plain `http://` addresses fail to log in. Use the HTTPS address or set `COOKIE_SECURE=false`.
- **Update… fails at `git pull`.** The log says why: usually local changes in the folder (`git status` on the Pi), or a private HTTPS repository without stored credentials (use the SSH URL with the folder owner's key).
- **Restore a backup.** `docker compose down`, `gunzip -c data/backups/raspberry-YYYYMMDD-HHMM.db.gz > data/metrics.db`, `docker compose up -d`.
- **The Telegram code does not arrive.** Check `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` ("Prova Telegram" in System → Avvisi). To get in meanwhile: `TWOFA=false` in `.env`, then `docker compose up -d`.
- **Forgot the password.** Change `DASH_PASSWORD` in `.env`, `docker compose up -d`.

## Known limits

- One shared password, no separate users.
- The interface is in Italian only and dark only. Texts are plain strings in `app/static`, a translation layer is a welcome contribution.
- The Monitor checks TCP ports and HTTP(S), no ICMP ping and no push/heartbeat monitors.
- One Docker host, one Raspberry per dashboard.
- Only containers that exist in Docker are listed. Once removed (from the dashboard or with `docker rm`) a container is gone from the list.
- Not every Raspberry Pi model has been tested on real hardware (see [Supported hardware](#supported-hardware)).

## License

[MIT](LICENSE)

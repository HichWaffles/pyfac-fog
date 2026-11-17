# pyfac-fog

PYFAC reads CVs by handing each step to a "fog" of laptops. One laptop is the **host**; the others **join** and do the
reading with their GPU. Everything runs in Docker: the only thing to install is
[Docker Desktop](https://www.docker.com/products/docker-desktop/).

## How to run

### The host (one laptop)

```powershell
.\host.ps1                       # Windows    (macOS, Linux: ./host.sh)
```

First run: 10 to 15 minutes (images, virus signatures, skill index). It opens the dashboard,
<http://127.0.0.1:7901>; the orchestrator view (each CV as a graph of its steps) is <http://127.0.0.1:7901/admin>.
On Windows, accept the administrator prompt once: it opens ports 7900, 8443 and 8444 to the network.

Then, for each friend:

```powershell
.\host.ps1 invite -Name ali      # host\invites\ali.invite   (./host.sh invite ali)
```

Give the file to that friend yourself (USB, AirDrop, chat). It works once, for 24 hours.

### Each friend's laptop

Get the repo (clone it, or download `http://<host address>:7900/kit.zip` from the host), put the invite in the
folder, and run in that folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\join.ps1 -Invite .\ali.invite      # Windows
./join.sh --invite ./ali.invite                                                # macOS, Linux
```

It builds the images and downloads the models the first time (about 3.5 GB with an NVIDIA GPU, 1 GB without; run
`join.ps1 -Prepare` beforehand to do that at home), then opens the laptop's own page, <http://127.0.0.1:7800>, with a
Pause button.

### Day to day

| Host | Friend's laptop |
|---|---|
| `.\host.ps1 status` · `logs` · `stop` | `.\fog.ps1 status` · `pause` · `resume` · `stop` · `leave` |
| `.\host.ps1 -AllowCode`: a join code on the dashboard instead of invites (anyone who sees it can join) | `.\join.ps1 -Class <host> -Code <code> -Name <name>` with that code |

**Accounts** for the admin app and the recruiting site: a username and password each, not Google (which can't
send anyone back to a classroom address). The host's first start makes the owner, `admin`, and shows its password
once. `.\host.ps1 account -Name ali` makes another (its password, shown once, is for you to hand over);
`-Action reset | disable | enable | remove | list`. An account only proves who someone is: `ali@fog.local` still has
to be made an admin (admin app, Admins) or a sponsor's recruiter (admin app, Recruiting).

On macOS and Linux: `./host.sh …` and `./fog.sh …`. More detail and troubleshooting: [`CLASS.md`](CLASS.md) (host),
[`host/CLASSMATES.md`](host/CLASSMATES.md) (friends).

## What's where

| | |
|---|---|
| `host.ps1`, `host.sh`, `host/` | The host: `host/compose.yml` (database, ClamAV, orchestrator, dashboard), `host/server.py` (dashboard, join desk, invites) |
| `join.ps1`, `join.sh`, `fog.ps1`, `fog.sh`, `docker-compose.yml` | A friend's laptop: the workers and their page on 7800 |
| `ui/` | Every page: React, Vite, Tailwind, in pyfac-12's design. Built inside Docker |
| `pyfac_fog/` | The laptop worker: resume_extractor's agent plus pause and a status API |
| `extractor/` | A snapshot of pyfac-12's `resume_extractor` (orchestrator, pipeline, agent, recruiting service), from its last commit. Don't edit it: `python tools/sync_extractor.py` refreshes it |
| `apps/` | Snapshots of pyfac-12's admin app and recruiting site, with the fog's patches (`fog-patches/`: sign-in by username and password). `python tools/sync_apps.py` refreshes them |
| `pyfac_fog/planner.py`, `pyfac_fog/accounts.py` | The fog's planner over the extractor's (merge on the host, cleanup beside linking); the accounts |
| `harness/`, `tests/` | The orchestrator with simulated laptops, and the tests (see below) |

pyfac-12 is only ever read: the fog's changes live here, as layers (`pyfac_fog/`) and patches (`fog-patches/`).

**Security.** Each laptop makes its own key, which never leaves it. The orchestrator signs a certificate for it, and
every connection is mutual TLS; results and tasks are signed both ways. An invite carries one-time tokens (the host
stores only their hashes) and the host's certificate, so nothing secret crosses the Wi-Fi. Every laptop that joins
sees the CVs' text: send only fictional samples, or CVs whose owners agreed. Account passwords are stored as scrypt
hashes; after 5 wrong ones for a username (or 20 from one browser) in 10 minutes, sign-in waits 1 minute, then 2, 4,
up to 15.

## Development

Python 3.12, then `pip install -e "./extractor[orchestrator,dev]" -e ".[dev]"` in a venv, and the extractor's dev
Postgres (`docker compose -f extractor/docker-compose.dev.yml up -d postgres`).

```bash
python -m pytest                 # laptop side, join desk, every fog scenario (Postgres on 127.0.0.1:55432, or HARNESS_PG)
python -m harness.run            # the real orchestrator with simulated laptops: slow, flaky, unplugged, paused, dropped
cd ui && npm run dev             # the pages with hot reload, against a running host
```

`.github/workflows/` runs the tests and builds the laptop images on every push.

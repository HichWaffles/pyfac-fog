# pyfac-fog

PYFAC reads CVs by handing each step to a "fog" of laptops. One laptop is the **host**; the others **join** and do the
reading with their GPU. Everything runs in Docker: the only thing to install is
[Docker Desktop](https://www.docker.com/products/docker-desktop/).

## How to run

### The host (one laptop)

```powershell
.\host.ps1                       # Windows    (macOS, Linux: ./host.sh)
```

First run: 10 to 15 minutes (downloading the images, virus signatures, skill index). It opens the dashboard,
<http://127.0.0.1:7901>; the orchestrator view (each CV as a graph of its steps) is <http://127.0.0.1:7901/admin>.
On Windows, accept the administrator prompt once: it opens ports 7900, 8443 and 8444 to the network.

Then, for each friend:

```powershell
.\host.ps1 invite -Name ali      # host\invites\ali.invite   (./host.sh invite ali)
```

Give the file to that friend yourself (USB, AirDrop, chat). It works once, within 14 days.

### Each friend's laptop

Get the repo (clone it, or download `http://<host address>:7900/kit.zip` from the host), put the invite in the
folder, and run in that folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\join.ps1 -Invite .\ali.invite      # Windows
./join.sh --invite ./ali.invite                                                # macOS, Linux
```

It downloads the images and the models the first time (about 3.5 GB with an NVIDIA GPU, 1 GB without; run
`join.ps1 -Prepare` beforehand to do that at home), then opens the laptop's own page, <http://127.0.0.1:7800>, with a
Pause button.

### Day to day

| Host | Friend's laptop |
|---|---|
| `.\host.ps1 status` · `logs` · `stop` | `.\fog.ps1 status` · `pause` · `resume` · `stop` · `leave` |
| `.\host.ps1 -AllowCode`: a join code on the dashboard instead of invites (anyone who sees it can join) | `.\join.ps1 -Class <host> -Code <code> -Name <name>` with that code |

**Updates** come by themselves. Every push to main is tested, built and tagged `stable` on GHCR (see Deployment
below). An updater runs on the host and on each laptop, and swaps in the new release without cutting work short:

- **The host leads.** Its updater follows `stable`, checking every couple of minutes. The orchestrator finishes its
  own steps first; laptops keep their results and deliver them when it's back.
- **The laptops follow the host.** Every 30 s a laptop's updater asks the host's join desk (`/api/fleet`) which
  worker the orchestrator expects, and runs exactly that one: it pauses the worker, waits for its tasks, swaps it and
  resumes it. A laptop never gets ahead of the host, and follows it within seconds; it downloads new images ahead of
  time, so the switch needs no download.

A laptop running another **worker version** than the host expects gets no work until it catches up. The worker
version is a fingerprint of the laptop's code, so only a push that changes the worker sidelines the laptops; a push
that only changes the host, the docs or the other pages leaves them working. Overview and Topology show each laptop's
release and worker version, marked *outdated* when it's behind. By hand: `.\fog.ps1 update` on a laptop, or `.\host.ps1 -Build` for a
host built from this folder (development; updates are off then).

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
| `host.ps1`, `host.sh`, `host/` | The host: `host/compose.yml` (database, ClamAV, orchestrator, dashboard, updater), `host/dashboard/` (the dashboard server: class page, orchestrator view, join desk, invites) |
| `join.ps1`, `join.sh`, `fog.ps1`, `fog.sh`, `docker-compose.yml` | A friend's laptop: the workers and their page on 7800 |
| `ui/` | Every page: React, Vite, Tailwind, in PYFAC 12's design. Built inside Docker |
| `pyfac_fog/` | The laptop worker (resume_extractor's agent plus pause and a status API), and the updater every machine runs |
| `extractor/` | The extractor (`resume_extractor`: orchestrator, pipeline, agent, recruiting service), the fog's own code; `pyfac_fog/` layers sit on it |
| `apps/` | The admin app and the recruiting site, signing in by username and password (`lib/fog-auth.ts`) |
| `pyfac_fog/planner.py`, `pyfac_fog/accounts.py` | The fog's planner over the extractor's (merge on the host, cleanup beside linking); the accounts |
| `harness/`, `tests/` | The orchestrator with simulated laptops, and the tests (see below) |

**Security.** Each laptop makes its own key, which never leaves it. The orchestrator signs a certificate for it, and
every connection is mutual TLS; results and tasks are signed both ways. Certificates last 24 hours and renew while
connected: a laptop away longer joins again with a new invite, and its workers enroll again by themselves. An invite
carries one-time tokens (the host stores only their hashes) and the host's certificate, so nothing secret crosses the
Wi-Fi. Every laptop that joins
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

**Style.** One formatter per language, checked in CI before the tests:

```bash
pip install ruff==0.8.4 && ruff check --fix . && ruff format .     # Python, configured in pyproject.toml
npm install && npm run format                                     # TypeScript in ui/ and apps/ (Prettier)
```

## Deployment

`.github/workflows/deploy.yml`, on every push to main:

1. **Tests.** `tests.yml` runs them, against Postgres.
2. **Images.** Every image is pushed as `sha-<commit>`, with the commit baked in (`FOG_BUILD`):
   - `pyfac-class-orchestrator`: the orchestrator, with the fog's planner and the host's setup inside.
   - `pyfac-class-dashboard`.
   - `pyfac-fog-updater`.
   - The laptop's images: `pyfac-fog-llm` and `pyfac-fog-embed` (the workers) and `pyfac-fog-status` (its page).
     These carry the worker version (`docker/worker_version.py`: a fingerprint of the files they're built from), and
     are built only when it changes. Otherwise the image already built for that version is reused, so the laptops'
     updaters find nothing to do.
3. **Release.** Only once every image is pushed, each one is tagged `stable` (and `latest`).

The updaters follow `stable` (`pyfac_fog/updater.py`):

- They talk to the machine's Docker engine and pull only the images their own containers name.
- Each new container gets its old container's settings: ports, volumes, GPU and networks.
- A release that isn't healthy within four minutes is rolled back to the previous one.
- They log one line per round, also when everything is current: an updater that goes quiet has stopped. They restart
  with Docker, even after a stop.

The newest push wins: an older run never moves `stable` back. Layers are cached between runs, so a small commit means
a small download.

**Once, by hand:** make each `pyfac-*` package public. On GitHub, open the package, then **Package settings → Change
visibility → Public**. Laptops and the host can then download the images without logging in. Until then, `host` and
`join` build the images themselves from the folder, and the updaters just log that they can't pull.

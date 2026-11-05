# pyfac-fog

The PYFAC fog in one repo: the orchestrator that reads CVs by handing their steps to laptops, the laptop worker, a
one-command join, controls and a status page on the laptop, a host and dashboard for a class run, and a harness that
tests the fog with simulated laptops.

## What's where

| | What | Where |
|---|---|---|
| **The extractor** | The orchestrator (the pipeline, the scheduler and its laptop scores, the gRPC gateway with mutual TLS, the API, migrations), the task handlers laptops run, the node agent, the protocol, specs and tests | `extractor/` |
| **The pipeline** | What runs after what for a CV, and where: scan, read, split, extract per section, merge, link skills to ESCO, summaries, vectors, cleanup, save | `extractor/orchestrator/pipeline.py`; how a laptop is chosen: `extractor/orchestrator/qos.py` |
| **Host** | A class run on one laptop: the orchestrator in fog mode, Postgres, ClamAV, a dashboard, a join desk | `host/`, [`CLASS.md`](CLASS.md) |

`extractor/` is a snapshot of `resume_extractor` from the pyfac-12 repo, where it's developed: the same code runs the
site's extraction on Azure. Don't edit it here. Change pyfac-12, then `python tools/sync_extractor.py` (it records the
commit in `extractor/SNAPSHOT.md`). The snapshot leaves out what isn't the fog's: the recruiting services, the
benchmarks, the evaluation CVs (real people), keys and `.env` files.

The laptop side builds on the extractor's node agent without changing it:

| | What | Where |
|---|---|---|
| **Join** | One command: checks Docker, looks at the GPU, picks the workers, writes `.env` and `config/ca.crt`, starts the containers, waits until the orchestrator accepts them | `join.ps1` (Windows), `join.sh` (macOS, Linux) |
| **Control** | `status`, `pause`, `resume`, `open`, `logs`, `stop`, `start`, `update`, `leave` | `fog.ps1`, `fog.sh` |
| **Status page** | `http://127.0.0.1:7801`: both workers on one page, what each is doing, a Pause button, battery, recent tasks | `pyfac_fog/status.html` |
| **Worker** | resume_extractor's agent, unchanged, plus a state the laptop can read and a pause the laptop can set | `pyfac_fog/agent.py`, `pyfac_fog/control.py` |
| **Harness** | The real orchestrator and simulated laptops on one machine, with fake models: who gets which task when laptops are slow, flaky, unplugged, paused, stopped or drop off | `harness/` |

## A class run

[`CLASS.md`](CLASS.md): one laptop hosts (`host\host.ps1 prepare`, then `start`): the orchestrator in fog mode,
Postgres, ClamAV and a dashboard for the projector. Classmates join with one short command, using the code on the
screen (`join.ps1 -Class <host> -Code <code> -Name <name>`), from a kit they downloaded the night before
(`join.ps1 -Prepare`). [`host/CLASSMATES.md`](host/CLASSMATES.md) is their one-pager.

## Joining a laptop

You need Docker Desktop (Windows, macOS) or Docker Engine (Linux), running. From an admin you need:
- one token per worker you'll run (admin app → Laptops → Create token);
- the orchestrator's address and its `ca.crt` (public; the admin has it).

Then, from this folder:

```powershell
.\join.ps1 -Orchestrator extract.pyfac.com -Name hich-laptop -LlmToken <token> -EmbedToken <token> -Ca .\ca.crt
```

```bash
./join.sh --orchestrator extract.pyfac.com --name hich-laptop --llm-token <token> --embed-token <token> --ca ./ca.crt
```

It picks the workers by itself:

| The laptop has | It runs |
|---|---|
| An NVIDIA GPU with 4 GB or more | the LLM worker on the GPU, and the embedding worker on the CPU |
| A Mac with Ollama running | the LLM worker on the Mac's Ollama (Apple GPU), and the embedding worker |
| Neither | the embedding worker only (`-CpuLlm` / `--cpu-llm` runs the LLM on the CPU too: minutes per CV) |

`-Workers llm|embed|both` overrides it. The first start downloads the models (`qwen3:4b` ≈ 2.5 GB,
`qwen3-embedding:0.6b` ≈ 0.6 GB), then each worker enrolls and connects; the script waits for that and opens the
status page. Rerunning it keeps the laptop's identity (tokens are then ignored).

## Day to day

```powershell
.\fog.ps1 status     # what each worker is doing
.\fog.ps1 pause      # no new work; running tasks finish. Survives restarts until you resume
.\fog.ps1 resume
.\fog.ps1 stop       # running tasks go back to the fleet at once; nothing is lost
.\fog.ps1 update     # newer images, then restart
.\fog.ps1 leave      # stop and delete this laptop's identity; then ask an admin to revoke it
```

(`./fog.sh …` on macOS and Linux.) The status page does the same pause and resume with one button.

What the fleet already does without you: a laptop unplugged below 30 % battery gets no work; a laptop that sleeps or
loses Wi-Fi has its tasks moved to another laptop within about half a minute and picks up again when it's back; a slow or
failing laptop gets fewer tasks.

**How the fleet picks a laptop.** Each worker tells the orchestrator what the laptop is (GPU, cores, memory: `join`
writes them to `.env` as `FOG_*`) and exactly which build of each model it holds (quantisation and digest, read from
Ollama). The hardware is only a starting estimate, and it can only lower a laptop's chances, never raise them; within a
few tasks the orchestrator goes by what the laptop actually did: how often its tasks succeed, how fast they are next to
laptops on the same model build, whether it stays online, and how busy the laptop is with other things (the worker
reports CPU and memory use, measured while none of its own tasks runs). The admin app's Laptops page shows the result
as a reliability and a speed score per laptop, and flags one that runs far slower than its hardware should.

Models: an embedding worker must hold exactly the orchestrator's build, or it gets no embedding work. An LLM worker
must run a validated quantisation (`Q4_K_M` or `Q8_0`). Note that Ollama's `qwen3:4b` tag is a moving target: it now
points to the 2507 "thinking" build, a different model from `qwen3:4b-q4_K_M`. Laptops that pulled it at different
times can hold different builds; the orchestrator compares them separately.

**Privacy.** CV text and task data stay in memory only; nothing is written to the laptop's disk except the worker's
key, certificate and pause switch (the `identity-*` volumes). The status page shows task types and counts, never CV
content, and is reachable only from the laptop itself (published on 127.0.0.1, and it refuses other hosts and other
sites' pages).

## Images

`.github/workflows/images.yml` builds `ghcr.io/<owner>/pyfac-fog-llm` and `pyfac-fog-embed` on every push to main, from
this repo alone: the node image from `extractor/node/`, plus `pyfac_fog`. The packages start private; make them public
for laptops to download them. Until then, `join` builds them on the laptop from `extractor/` (about 5 minutes, once).

## Setting up (host, harness, tests)

Python 3.12, then once:

```powershell
.\host\host.ps1 setup        # .venv with extractor/ and pyfac_fog (or: pip install -e "./extractor[orchestrator,dev]" -e ".[dev]")
```

## The harness

The real orchestrator in fog mode (gRPC, mutual TLS, Postgres), with simulated laptops that each have their own
identity, status page and behaviour. Models are the extractor's test fakes, so no Ollama is needed.

```bash
docker compose -f extractor/docker-compose.dev.yml up -d postgres     # once

.venv/Scripts/python -m harness.run              # every scenario
.venv/Scripts/python -m harness.run pause drop   # some
```

| Scenario | Laptops | Checks |
|---|---|---|
| `steady` | three healthy | every CV completes; the work spreads over all three |
| `slow-and-flaky` | fast, slow (3 s a task), flaky (40 % failures) | every CV completes; the fast one does the most |
| `battery` | plugged, unplugged at 20 %, unplugged at 80 % | the one at 20 % gets nothing; the one at 80 % helps |
| `pause` | two; the owner pauses one from its status page, then resumes | no task reaches it while paused |
| `drop` | two; one vanishes mid-run and comes back 8 s later | every CV completes; it rejoins with its saved identity |
| `stop` | two; one gets `docker stop` mid-task | its running tasks are handed back and finished elsewhere |

Each prints a timeline, a who-did-what table and PASS/FAIL, and writes `harness/out/<scenario>.md`.
`PYFAC_EXTRACTOR=path` uses another copy of the extractor (pyfac-12's, to try a change before syncing); `HARNESS_DB` names the scratch database (it is dropped
and recreated on each scenario).

## Tests

```bash
.venv/Scripts/python -m pytest                                  # laptop side, join desk, every fog scenario
.venv/Scripts/python -m pytest -m "not postgres"                # without Postgres
cd extractor && ../.venv/Scripts/python -m pytest -m "not ollama"   # the extractor's own tests
```

`.github/workflows/tests.yml` runs all of them on every push, with Postgres.

## Open points

- **Embeddings.** The deployed orchestrator embeds with `text-embedding-3-large` (Azure OpenAI). A worker whose
  embedding model differs from the orchestrator's gets no embedding tasks, so until the orchestrator uses
  `qwen3-embedding:0.6b` the embedding worker would sit idle.
- **Where laptops connect.** The orchestrator's gRPC ports (8443, 8444) must be reachable from the laptops; the
  current Azure deployment runs single mode with an internal-only extractor, so fog mode needs its own endpoint first.
- **Models.** Laptops run `qwen3:4b-thinking-2507-q4_K_M`, the build the pipeline was tuned on, pinned. The
  orchestrator's own `LLM_MODEL` (single mode) still says `qwen3:4b`, which resolves to the same build today.

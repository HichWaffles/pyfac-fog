# pyfac-fog

The laptop side of the PYFAC fog: joining a teammate's laptop to the fleet in one command, controlling it from the
laptop, seeing what it's doing, and testing the fog's behaviour without real laptops.

The fog itself lives in [`pyfac-12/resume_extractor`](../pyfac-12/resume_extractor): the orchestrator hands CV tasks
to laptops over mutual TLS, and its node agent (`resume_extractor/node/`) does the work. This repo doesn't change
either. It builds on the agent:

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

`.github/workflows/images.yml` builds `ghcr.io/<owner>/pyfac-fog-llm` and `pyfac-fog-embed` on every push to main: each
is resume_extractor's node image (`resume-node-llm`, `resume-node-embed`) plus `pyfac_fog`. When pyfac-12 ships a new
node image, run the workflow by hand so laptops get it with `fog update`. `docker compose build` builds them locally
instead (`join` falls back to that when it can't download them).

## The harness

The real orchestrator in fog mode (gRPC, mutual TLS, Postgres), with simulated laptops that each have their own
identity, status page and behaviour. Models are resume_extractor's test fakes, so no Ollama is needed.

```bash
# once: resume_extractor's venv and its dev Postgres
cd ../pyfac-12/resume_extractor && docker compose -f docker-compose.dev.yml up -d postgres && cd -

../pyfac-12/resume_extractor/.venv/Scripts/python -m harness.run              # every scenario
../pyfac-12/resume_extractor/.venv/Scripts/python -m harness.run pause drop   # some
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
`PYFAC_EXTRACTOR=path` points at resume_extractor elsewhere; `HARNESS_DB` names the scratch database (it is dropped
and recreated on each scenario).

## Tests

```bash
../pyfac-12/resume_extractor/.venv/Scripts/python -m pytest              # control surface + every scenario
../pyfac-12/resume_extractor/.venv/Scripts/python -m pytest -m "not postgres"   # without Postgres
```

## Open points

- **Embeddings.** The deployed orchestrator embeds with `text-embedding-3-large` (Azure OpenAI). A worker whose
  embedding model differs from the orchestrator's gets no embedding tasks, so until the orchestrator uses
  `qwen3-embedding:0.6b` the embedding worker would sit idle.
- **Where laptops connect.** The orchestrator's gRPC ports (8443, 8444) must be reachable from the laptops; the
  current Azure deployment runs single mode with an internal-only extractor, so fog mode needs its own endpoint first.
- The admin app's Laptops page still tells people to use `resume_extractor/node/.env`; it should point here.
- **Which `qwen3:4b`.** Pin `MODEL` to one build (`qwen3:4b-q4_K_M`, or the 2507 thinking build the bare tag now
  points to) once the test CVs say which reads better; the orchestrator's own `LLM_MODEL` should match.

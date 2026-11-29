# Class run: the host's checklist

Your laptop is the **host**: the orchestrator in fog mode, its database, ClamAV and the dashboard, all in Docker. It
runs no model; your friends' laptops do all the reading. At least one of them is a **CV reader** (an NVIDIA GPU with
4 GB or more, a Mac with Ollama, or any laptop with `-CpuLlm`, slowly), and any laptop can make **search vectors**.

You need Docker Desktop. Everything else comes in the images.

## Start

```powershell
.\host.ps1            # Windows
./host.sh             # macOS, Linux
```

That's the whole setup. The first time it downloads the images (the `stable` release on GHCR), ClamAV downloads its signatures and the skill index is
built: 10 to 15 minutes. On Windows it also opens ports 7900, 8443 and 8444 in the firewall (Windows asks for
administrator rights, once). Later starts take seconds. It opens the dashboard, <http://127.0.0.1:7901>: put it on the
projector. The orchestrator's view is <http://127.0.0.1:7901/admin>: health, the queue, every laptop in detail, the
scheduler's decisions, and each CV as a graph of its steps with where each one ran.

## Updates

Every push to main reaches the host and the laptops within a few minutes, during class too. Nothing to do:

- The host's updater swaps the dashboard, then the orchestrator.
- The orchestrator stops handing out work. It finishes the steps it runs itself and comes back on the new release.
  Laptops keep their running tasks and deliver the results once it's back.
- Each laptop's updater follows your host: as soon as the orchestrator expects a new worker, it pauses each
  worker, waits for its tasks, swaps it for that worker and resumes it. A laptop never runs ahead of your host.

A laptop running an older worker gets no work until it has updated. Only a push that changes the laptops' code
does that; the others leave them working. The orchestrator view shows each laptop's release and worker version, in
red when it's outdated. A release that doesn't start healthy is rolled back to the previous one.
`.\host.ps1 -Build` runs images built from this folder instead (development); updates are then off.

## Let friends in

**The kit.** Friends download it from your laptop at `http://<your address>:7900/kit.zip` (the start command prints
the address). It holds no secret. They unzip it and, ideally the night before, run `join -Prepare` (images and about
3 GB of models; class Wi-Fi won't do that for many laptops at once).

**An invite each.** Nothing secret crosses the Wi-Fi this way:

```powershell
.\host.ps1 invite -Name ali         # host\invites\ali.invite   (macOS, Linux: ./host.sh invite ali)
```

Or on the orchestrator view: **Invite a laptop**. Give the file to that person yourself (USB stick, AirDrop, in
person). It holds their one-time tokens, valid 14 days (the host keeps only their hashes), and the certificate their
laptop checks your host against. They run, from the kit's folder:

```powershell
powershell -ExecutionPolicy Bypass -File .\join.ps1 -Invite .\ali.invite
./join.sh --invite ./ali.invite                                   # macOS, Linux
```

Their laptop makes its own key, which never leaves it, and opens its own page at <http://127.0.0.1:7800>.

**Or a class code**, for a room of people you don't hand files to: `.\host.ps1 -AllowCode` shows a 4-digit code on
the dashboard. Anyone who sees the screen can use it, and it travels over the Wi-Fi in the clear. `-InvitesOnly` turns
it off again; `-NewCode` changes it.

```powershell
.\host.ps1 status     # what runs, the laptops
.\host.ps1 logs       # the orchestrator's and dashboard's logs
.\host.ps1 stop       # everything stops; the class database and the laptops' identities are kept
```

## When something goes wrong

| What you see | Why, and what to do |
|---|---|
| Friends get "no answer" from the host | The firewall rule wasn't added (rerun `.\host.ps1`, accept the prompt), or the Wi-Fi keeps devices apart (many school networks do). Then turn on your phone's hotspot, everyone joins it, rerun `.\host.ps1`, and friends rerun their join command: their identity is kept, so no new invite is needed (unless the laptop was offline more than a day, below) |
| The address looks wrong (`10.147…` is often a VPN) | `.\host.ps1 -HostIp <your Wi-Fi address>` (`ipconfig` shows it) |
| CVs stay "waiting for a laptop" | No CV reader connected: someone with an NVIDIA GPU joins, or a strong laptop joins with `-CpuLlm` (minutes per CV) |
| A laptop "gets no work" | Its reason is on the orchestrator view: usually another build of a model. On that laptop: `docker compose down`, then the join command again |
| A laptop shows **outdated** | It runs an older worker than the host expects. Its updater brings it along within minutes. If it stays outdated (no internet, updates off), run `.\fog.ps1 update` on that laptop |
| Is a laptop's updater alive? | On that laptop: `docker compose logs --tail 3 updater`. A live one writes a line about every 2 minutes, `all current (3 checked)` when there's nothing to do |
| "refused by the orchestrator" on a friend's laptop | Their invite was already used, expired or revoked: make a new one |
| A friend's laptop says its certificate expired; the orchestrator logs `CERTIFICATE_VERIFY_FAILED: certificate has expired` | It was offline more than a day: laptop certificates last 24 hours and renew only while connected. Make them a new invite; joining with it, the worker enrolls again by itself (a new laptop on the orchestrator view; the old one stays offline) |
| The start says the setup (init) failed | Its log is printed; often the model download for the skill index was cut off. Rerun `.\host.ps1` |

## After class

`.\host.ps1 stop`. The class database stays in Docker volumes; `docker compose -f host\compose.yml down -v` removes it
with everything else the host made. Friends leave with `.\fog.ps1 leave`.

## What's settled for the run

- **Models.** CV readers run `qwen3:4b-thinking-2507-q4_K_M`, pinned so every laptop holds the same build. Search
  vectors use `qwen3-embedding:0.6b` (build `ac6da0dfba84`, Q8_0), the one the skill index is made with. A laptop holding
  another build of it gets no embedding work.
- **The skill index.** Without the ESCO zips (`extractor\data\ontology\esco`, see its README) the host imports only the
  IT vocabulary: every step of a CV runs, tech skills get linked, other skills stay as written.
- **Trust.** Every laptop that joins is trusted: it sees the CVs' text. Send only the fictional samples, or CVs whose
  owners agreed.

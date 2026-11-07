# Class run: the host's checklist

Your laptop is the **host**: the orchestrator in fog mode, Postgres, ClamAV and a dashboard for the projector. It runs
no model. Classmates' laptops do all the reading: at least one **CV reader** (an NVIDIA GPU with 4 GB or more, a Mac
with Ollama, or any laptop with `-CpuLlm`, slowly) and one **search vectors** worker (any laptop).

Everything below is PowerShell, from the `pyfac-fog` folder. Classmates get `CLASSMATES.md` inside their kit.

## Tonight

1. **Docker Desktop running**, then:
   ```powershell
   .\host\host.ps1 prepare
   ```
   It starts Postgres and ClamAV (the first time, ClamAV downloads its signatures: 5 to 10 minutes) and creates
   the class database, `pyfac_class`. It copies only the ESCO ontology into it from your dev database: no CV and no
   person. The dev database holds real CVs, and the class run never touches it. Then it builds the sample CVs (fictional)
   and the classmates' kit.

   If there's no ESCO index anywhere, it builds one once with the embedding model. It uses this laptop's Ollama if it
   runs one (`ollama pull qwen3-embedding:0.6b` first). Otherwise a classmate's laptop runs
   `OLLAMA_HOST=0.0.0.0 ollama serve`, and you rerun with `.\host\host.ps1 prepare -OllamaUrl http://<that laptop>:11434`.
   Without the ESCO zips (`extractor\data\ontology\esco`, see its README), it imports only the IT vocabulary
   (`it_skills.json`). That's enough for a rehearsal: every step runs and tech skills get linked, while other skills
   stay as written.

   Postgres and ClamAV listen on 127.0.0.1:15432 and 13310 (`host\compose.host.yml`), not the dev ports 55432 and
   53310, which Windows with Hyper-V or WSL often reserves at boot.
2. **The firewall**, once (Windows asks for administrator rights):
   ```powershell
   .\host\host.ps1 firewall
   ```
3. **Send the kit**, `host\run\kit\pyfac-fog-class.zip` (about 200 KB, no secrets in it), to classmates, so they run
   `join -Prepare` at home tonight: images and about 3 GB of models. Class Wi-Fi won't do that for 20 laptops.

## In class

```powershell
.\host\host.ps1 start
```

The dashboard opens at <http://127.0.0.1:7900>: put it on the projector. It shows the class code and the join command,
for example `.\join.ps1 -Class 192.168.1.20 -Code 4821 -Name ali`. Each classmate types it and gets their own tokens.
Laptops show up in the table with their model, machine, reliability and speed. Drop a CV on the right (or click a
sample), and each step shows which laptop did it.

```powershell
.\host\host.ps1 status     # what runs, the laptops, their scores
.\host\host.ps1 logs       # the orchestrator's log
.\host\host.ps1 stop       # -All also stops Postgres and ClamAV
```

### Joining by invite (nothing secret over the Wi-Fi)

The class code travels in the clear, and anyone who sees the screen can use it. For a run with people you know, hand
each one an invite instead:

```powershell
.\host\host.ps1 start -InvitesOnly      # the class code stops working (kept until start -AllowCode)
.\host\host.ps1 invite -Name ali        # host\run\invites\ali: JOIN.txt and ca.crt
```

Give the folder to that person yourself (USB stick, AirDrop, in person). It holds their one-time tokens, valid
24 hours (the host keeps only their hashes), and the host's certificate. They copy `ca.crt` into their kit folder and run
the command in `JOIN.txt`. Joining then runs over TLS checked against that certificate, so a laptop on the same Wi-Fi
can neither join nor pose as the host. Their laptop makes its own key, which never leaves it.

## When something goes wrong

| What you see | Why, and what to do |
|---|---|
| Classmates get "no answer" from the host | The firewall (`host.ps1 firewall`), or the Wi-Fi keeps devices apart (many school networks do). Then turn on your phone's hotspot, everyone joins it, run `host.ps1 start` again, and classmates rerun their join command with the new address. They keep their identity, so no new token is used |
| The address on the dashboard looks wrong (`10.147…` is often a VPN) | `.\host\host.ps1 start -HostIp <your Wi-Fi address>` (`ipconfig` shows it) |
| CVs stay "waiting for a laptop" | No CV reader connected: someone with an NVIDIA GPU joins, or a strong laptop joins with `-CpuLlm` (minutes per CV) |
| A laptop "gets no work" | Its reason is under it: usually another build of a model. On that laptop: `docker compose down`, then the join command again |
| A laptop shows "low battery" | Unplugged below 30 %, it gets no work until it's plugged in |
| The code leaked to another class | `.\host\host.ps1 start -NewCode`. Laptops already in stay in |
| The orchestrator didn't start | The last log lines are printed; all of them are in `host\run\logs\orchestrator.log` |

## After class

```powershell
.\host\host.ps1 stop -All
```

The class database stays; `docker compose -f extractor\docker-compose.dev.yml exec postgres
dropdb -U resume pyfac_class` removes it. Laptops leave with `.\fog.ps1 leave`.

## What's settled for the run

- **Models.** CV readers run `qwen3:4b-thinking-2507-q4_K_M`: the build that the bare `qwen3:4b` tag points to today,
  which the pipeline was tuned on, now pinned so every laptop holds the same one. Search vectors use
  `qwen3-embedding:0.6b` (build `ac6da0dfba84`, Q8_0), the one the ESCO index was made with. A laptop holding another
  build of it gets no embedding work.
- **Embeddings come from the laptops**, not Azure: the class orchestrator uses `qwen3-embedding:0.6b` like them,
  so the search-vector workers have real work.
- **Laptops don't see their scores.** The scores decide who gets work; the dashboard shows them to the room.
- **Trust.** Every laptop that joins with the code is trusted (it sees the CVs' text). Send only the fictional
  samples, or CVs whose owners agreed.

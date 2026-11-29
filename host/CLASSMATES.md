# Joining the PYFAC fog

Your laptop helps read CVs during the run. Nothing stays on it afterwards except Docker images and the models (the
last command below removes them). It sees only the CVs sent during the run: fictional samples, or CVs whose owners
agreed.

## Before (about 20 minutes, mostly downloads)

1. Install **Docker Desktop**: <https://www.docker.com/products/docker-desktop/>. Windows: it asks for WSL 2; accept
   and restart if it says so. (The scripts start Docker Desktop themselves when it isn't running.)
2. Unzip this kit, open a terminal **in the `pyfac-fog` folder**, and run:

   Windows (PowerShell):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\join.ps1 -Prepare
   ```
   macOS, Linux:
   ```bash
   ./join.sh --prepare
   ```

   It looks at your GPU, downloads the images and the models: about 3.5 GB with an NVIDIA GPU (4 GB or more),
   about 1 GB without. It ends with **Ready**.

   On a Mac with Apple silicon, install Ollama first (<https://ollama.com>) so the CV reader uses the Mac's GPU;
   without it your laptop makes search vectors only, which helps too.

## Joining

The host hands you an invite, a file named after you (`ali.invite`). Keep it to yourself: whoever has it can join as
you, once. Put it in the `pyfac-fog` folder, then, on the same Wi-Fi as the host:

```powershell
powershell -ExecutionPolicy Bypass -File .\join.ps1 -Invite .\ali.invite
```
```bash
./join.sh --invite ./ali.invite
```

(If the host shows a class code on screen instead: `.\join.ps1 -Class <address> -Code <code> -Name <your-name>`.)

When it says **This laptop is in the fleet**, your laptop's page opens: <http://127.0.0.1:7800>. It shows what your
laptop is doing. **Pause** there any time you need it; it finishes what it started and takes nothing new.

```powershell
.\fog.ps1 status     # what it's doing
.\fog.ps1 pause      # no new work
.\fog.ps1 resume
```

Your laptop **updates itself** while it's in the fleet: when a new release comes out, it pauses, finishes the
tasks it's running, switches to the new release and takes work again. Nothing to do. Your page shows the release.
If the host's screen still calls your laptop **outdated** a few minutes after a release, run `.\fog.ps1 update`.

## After

```powershell
.\fog.ps1 leave                     # stops and forgets this laptop
docker compose down --rmi all -v    # removes the images and the downloaded models
```

## If something goes wrong

| It says | Do |
|---|---|
| Docker isn't running | Start Docker Desktop, wait for "Engine running", rerun |
| Can't reach the orchestrator | Same Wi-Fi as the host? Ask the host for their Wi-Fi address and join again with it: `.\join.ps1 -Invite .\ali.invite -Ip 192.168.x.y` (`--ip` on macOS, Linux). Still nothing: their firewall may be closed |
| refused by the orchestrator | Your invite was already used or has expired (14 days): ask the host for a new one, then `.\fog.ps1 leave` and join again |
| certificate expired (offline more than a day) | A laptop's certificate lasts 24 hours and renews only while it is connected. Ask the host for a new invite and join with it (`.\join.ps1 -Invite .\<name>.invite`): the worker enrolls again by itself. If it still says expired, `.\fog.ps1 leave` and join again |
| Not connected after 20 minutes | `.\fog.ps1 logs` and show the host |

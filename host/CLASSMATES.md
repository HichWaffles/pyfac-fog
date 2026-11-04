# Joining the PYFAC fog in class

Your laptop helps read CVs during the class run. Nothing stays on it afterwards except Docker images and the models
(remove them with the last command below). It sees only fictional sample CVs.

## Tonight (about 20 minutes, mostly downloads)

1. Install **Docker Desktop** and start it: <https://www.docker.com/products/docker-desktop/>.
   Windows: it asks for WSL 2; accept and restart if it says so.
2. Unzip this kit somewhere, open a terminal **in the `pyfac-fog` folder**, and run:

   Windows (PowerShell):
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\join.ps1 -Prepare
   ```
   macOS, Linux:
   ```bash
   ./join.sh --prepare
   ```

   It looks at your GPU, builds the worker images and downloads the models: about 3.5 GB with an NVIDIA GPU
   (4 GB or more), about 1 GB without. It ends with **Ready**.

   On a Mac with Apple silicon, install Ollama first (<https://ollama.com>) so the CV reader uses the Mac's GPU;
   without it your laptop makes search vectors only, which helps too.

## In class

Docker Desktop running, same Wi-Fi as the host. The host's screen shows an address and a code:

```powershell
powershell -ExecutionPolicy Bypass -File .\join.ps1 -Class 192.168.x.y -Code 1234 -Name your-name
```
```bash
./join.sh --class 192.168.x.y --code 1234 --name your-name
```

When it says **This laptop is in the fleet**, your status page opens (<http://127.0.0.1:7801>, or 7802). It shows
what your laptop is doing. **Pause** there any time you need it; it finishes what it started and takes nothing new.

```powershell
.\fog.ps1 status     # what it's doing
.\fog.ps1 pause      # no new work
.\fog.ps1 resume
```

## After class

```powershell
.\fog.ps1 leave                     # stops and forgets this laptop
docker compose down --rmi all -v    # removes the images and the downloaded models
```

## If something goes wrong

| It says | Do |
|---|---|
| Docker isn't running | Start Docker Desktop, wait for "Engine running", rerun |
| The class host said: no answer | Same Wi-Fi as the host? Tell the host: their firewall may be closed |
| wrong class code | Check the code on the screen (it can change if the host restarts) |
| refused by the orchestrator | `.\fog.ps1 leave`, then the join command again |
| Not connected after 20 minutes | `.\fog.ps1 logs` and show the host |

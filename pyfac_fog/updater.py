"""Keeps this machine's fog containers on the right build, smoothly. Every push to main is built and tagged `stable`
on GHCR (.github/workflows/deploy.yml); one updater runs on each machine (the host's compose file and each laptop's).

- The host leads: it follows `stable`.
- A laptop follows the host (UPDATE_FOLLOW, the join desk's /api/fleet): it runs exactly the worker version the
  host's orchestrator expects, from the image CI tagged worker-<version>. It never gets ahead of the host, and it
  follows within seconds of the host switching, whichever machine happens to check first. Meanwhile it downloads
  `stable` ahead of time (by digest, so no tag moves), so the switch itself needs no download.

Every UPDATE_INTERVAL_S, for each service in UPDATE_SERVICES (in that order), it finds the image the container
should run. When that's a new image:

1. drain: a laptop worker (UPDATE_DRAIN) is paused through its own control API, so it takes no new task, and the
   updater waits until the tasks it runs are done (up to UPDATE_DRAIN_MAX_S); the orchestrator drains itself on
   docker stop (it finishes the steps it runs, and laptops deliver theirs when it's back);
2. swap: the old container stops (with UPDATE_STOP_S of grace), the new one is created with the same settings (ports,
   volumes, GPU, networks, environment) and the new image, and started;
3. check: if it isn't healthy (or running, without a health check) within UPDATE_HEALTHY_S, it goes and the old one
   comes back: a bad build never leaves a machine without its service;
4. resume: a worker it paused takes work again (a pause its owner set stays).

The orchestrator gives work only to laptops on the worker version it expects (docker/worker_version.py), so a
laptop left behind is visible (the dashboard shows every version) and idle until this brings it along.

It talks to the Docker engine through /var/run/docker.sock, which is root on this machine: so it only ever pulls the
image its containers already name, and only for the services listed. Configuration (environment):
  UPDATE_PROJECT       the compose project (pyfac-class on the host, pyfac-fog on a laptop)
  UPDATE_SERVICES      comma-separated, in update order
  UPDATE_DRAIN         service=url,… of workers to drain first (their control API: /status, /pause, /resume)
  UPDATE_STOP_S        service=seconds,… of grace on stop (default 30)
  UPDATE_INTERVAL_S    between checks (default 120; ±15 % so a classroom of laptops doesn't pull at once)
  UPDATE_FOLLOW        a laptop: the URL of the host's /api/fleet, whose worker version it follows
  UPDATE_PREFETCH_S    a laptop: how often `stable` is downloaded ahead of time (default 120)
  UPDATES              off: change nothing (the machine stays on its build, and a laptop left behind gets no work)"""

from __future__ import annotations

import json
import logging
import os
import random
import time
from urllib.parse import quote

import httpx

log = logging.getLogger("fog.updater")
SOCKET = "/var/run/docker.sock"
COMPOSE_PROJECT, COMPOSE_SERVICE = "com.docker.compose.project", "com.docker.compose.service"


def pairs(text: str) -> dict[str, str]:
    return {k.strip(): v.strip() for k, v in (p.split("=", 1) for p in text.split(",") if "=" in p)}


class Docker:
    """The few Engine API calls the updater needs, over the local socket."""

    def __init__(self, client: httpx.Client | None = None):
        self.c = client or httpx.Client(
            transport=httpx.HTTPTransport(uds=SOCKET), base_url="http://docker", timeout=600
        )

    def get(self, path: str, **params):
        r = self.c.get(path, params=params)
        r.raise_for_status()
        return r.json()

    def post(self, path: str, body: dict | None = None, **params):
        r = self.c.post(path, params=params, json=body)
        if r.status_code not in (200, 201, 204, 304):
            raise RuntimeError(f"POST {path}: {r.status_code} {r.text[:300]}")
        return r.json() if r.content and r.headers.get("content-type", "").startswith("application/json") else None

    def delete(self, path: str, **params) -> None:
        self.c.delete(path, params=params)

    def pull(self, ref: str) -> None:
        repo, tag = split_ref(ref)
        with self.c.stream("POST", "/images/create", params={"fromImage": repo, "tag": tag}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"pull {ref}: {r.status_code}")
            for line in r.iter_lines():  # progress; an error comes as {"error": …} in the stream
                if line and '"error"' in line:
                    raise RuntimeError(f"pull {ref}: {json.loads(line).get('error')}")

    def image_id(self, ref: str) -> str:
        return self.get(f"/images/{quote(ref, safe='')}/json")["Id"]

    def local_id(self, ref: str) -> str | None:
        """The image this reference names on this machine, or None when it isn't here."""
        r = self.c.get(f"/images/{quote(ref, safe='')}/json")
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return r.json()["Id"]

    def tag(self, source: str, ref: str) -> None:
        repo, tag = split_ref(ref)
        self.post(f"/images/{quote(source, safe='')}/tag", repo=repo, tag=tag)

    def prefetch(self, ref: str) -> None:
        """Downloads what `ref` names now, by its digest: the layers arrive, and no tag here moves."""
        digest = self.get(f"/distribution/{quote(ref, safe='')}/json")["Descriptor"]["digest"]
        self.pull(f"{split_ref(ref)[0]}@{digest}")


def split_ref(ref: str) -> tuple[str, str]:
    """ghcr.io/x/pyfac-fog-llm:stable → (ghcr.io/x/pyfac-fog-llm, stable); no tag → latest; repo@sha256:… → the
    digest as the tag, which is how the Engine API pulls one."""
    if "@" in ref:
        repo, digest = ref.split("@", 1)
        return repo, digest
    last = ref.rsplit("/", 1)[-1]
    if ":" in last:
        repo, tag = ref.rsplit(":", 1)
        return repo, tag
    return ref, "latest"


def create_body(info: dict, image_config: dict, ref: str) -> dict:
    """The new container's settings: the old container's own, without what came from its old image (its ENV, labels,
    command, health check…), so the new image's defaults apply: a copied FOG_BUILD would report the old build."""
    cfg = info["Config"]
    old_env = set(image_config.get("Env") or [])
    old_labels = image_config.get("Labels") or {}
    body: dict = {
        "Image": ref,
        "Env": [e for e in cfg.get("Env") or [] if e not in old_env],
        "Labels": {k: v for k, v in (cfg.get("Labels") or {}).items() if old_labels.get(k) != v},
    }
    for key in ("Cmd", "Entrypoint", "WorkingDir", "User", "Healthcheck", "StopSignal", "ExposedPorts"):
        if cfg.get(key) not in (None, image_config.get(key)):
            body[key] = cfg[key]
    for key in ("Tty", "OpenStdin", "StopTimeout"):
        if cfg.get(key) is not None:
            body[key] = cfg[key]
    body["HostConfig"] = info["HostConfig"]
    networks = list((info.get("NetworkSettings") or {}).get("Networks", {}).items())
    if networks:
        name, net = networks[0]
        short = info.get("Id", "")[:12]
        aliases = [a for a in net.get("Aliases") or [] if a != short]  # Docker adds the id itself
        body["NetworkingConfig"] = {"EndpointsConfig": {name: {"Aliases": aliases}}}
    return body


class Updater:
    def __init__(
        self,
        docker: Docker,
        project: str,
        services: list[str],
        drain: dict[str, str] | None = None,
        stop_s: dict[str, int] | None = None,
        drain_max_s: float = 900,
        healthy_s: float = 240,
        control: httpx.Client | None = None,
        sleep=time.sleep,
        follow=None,
    ):
        self.d, self.project, self.services = docker, project, services
        self.follow = follow  # () -> the worker version the host expects, or None when it can't be had
        self.wanted: str | None = None
        self.drain_urls, self.stop_s = drain or {}, stop_s or {}
        self.drain_max_s, self.healthy_s, self.sleep = drain_max_s, healthy_s, sleep
        self.control = control or httpx.Client(timeout=10, trust_env=False)

    # the workers' own control API (pyfac_fog/control.py: localhost Host header, X-Fog on POSTs)
    def _ctl(self, method: str, url: str, path: str):
        port = url.rsplit(":", 1)[-1]
        r = self.control.request(method, url + path, headers={"Host": f"127.0.0.1:{port}", "X-Fog": "1"})
        r.raise_for_status()
        return r.json()

    def drain(self, svc: str) -> bool | None:
        """Pauses the worker and waits for its running tasks. Returns whether its owner had paused it already (then
        it stays paused afterwards), or None when its control API doesn't answer (it's swapped anyway: docker stop
        hands its tasks back to the fleet)."""
        url = self.drain_urls[svc]
        try:
            before = self._ctl("GET", url, "/status")
            owner_paused = bool(before.get("paused")) and before.get("paused_by") == "laptop"
            self._ctl("POST", url, "/pause")
        except httpx.HTTPError as exc:
            log.warning("%s: can't drain it (%s); its tasks go back to the fleet on stop", svc, type(exc).__name__)
            return None
        deadline = time.monotonic() + self.drain_max_s
        while time.monotonic() < deadline:
            try:
                running = self._ctl("GET", url, "/status").get("running") or []
            except httpx.HTTPError:
                break
            if not running:
                log.info("%s: drained", svc)
                return owner_paused
            self.sleep(3)
        log.warning("%s: still busy after %.0f s; its tasks go back to the fleet on stop", svc, self.drain_max_s)
        return owner_paused

    def resume(self, svc: str) -> None:
        url = self.drain_urls[svc]
        for _ in range(60):
            try:
                self._ctl("POST", url, "/resume")
                log.info("%s: taking work again", svc)
                return
            except httpx.HTTPError:
                self.sleep(2)
        log.warning("%s: couldn't resume it; it stays paused (fog resume)", svc)

    # the docker side
    def containers(self) -> dict[str, dict]:
        rows = self.d.get(
            "/containers/json", all="1", filters=json.dumps({"label": [f"{COMPOSE_PROJECT}={self.project}"]})
        )
        return {r["Labels"].get(COMPOSE_SERVICE): r for r in rows}

    def healthy(self, cid: str, steady_s: float = 30) -> bool:
        """Healthy, or running steadily for `steady_s` without being declared unhealthy. A laptop worker's own health
        check only passes once it's connected to the orchestrator, which may be updating too: that's no reason to
        roll a good worker back. What fails: exiting, restarting (a crash loop), or "unhealthy"."""
        deadline = time.monotonic() + self.healthy_s
        started = time.monotonic()
        while time.monotonic() < deadline:
            info = self.d.get(f"/containers/{cid}/json")
            state = info["State"]
            if not state.get("Running") or state.get("Restarting") or info.get("RestartCount", 0) > 0:
                return False
            health = (state.get("Health") or {}).get("Status")
            if health == "healthy":
                return True
            if health == "unhealthy":
                return False
            if time.monotonic() - started >= steady_s:
                return True
            self.sleep(3)
        return False

    def target(self, ref: str) -> tuple[str | None, str]:
        """The image the container should run, and what to report when there's nothing to do: following the host,
        the worker it expects (CI tags it worker-<version>); otherwise what `ref` (stable) names on the registry."""
        if not self.follow:
            self.d.pull(ref)
            return self.d.image_id(ref), "current"
        if not self.wanted:
            return None, "waiting for the host"
        wanted = f"{split_ref(ref)[0]}:worker-{self.wanted}"
        image = self.d.local_id(wanted)
        if image is None:
            self.d.pull(wanted)
            image = self.d.image_id(wanted)
        return image, "current"

    def update(self, svc: str, summary: dict) -> str:
        info = self.d.get(f"/containers/{summary['Id']}/json")
        ref = info["Config"]["Image"]
        if "@" in ref:
            return "pinned"
        new_image, unchanged = self.target(ref)
        if new_image is None or new_image == info["Image"]:
            return unchanged
        if self.follow:
            self.d.tag(new_image, ref)  # compose's own tag (stable) names what runs, so `compose up` keeps it
        old_image = self.d.get(f"/images/{info['Image']}/json")
        body = create_body(info, old_image.get("Config") or {}, ref)
        drained = svc in self.drain_urls
        owner_paused = self.drain(svc) if drained else None
        name, old = info["Name"].lstrip("/"), info["Id"]
        log.info("%s: updating to %s (%s)", svc, new_image[7:19], ref)
        self.d.post(f"/containers/{old}/stop", t=str(self.stop_s.get(svc, 30)))
        self.d.post(f"/containers/{old}/rename", name=f"{name}-previous")
        if "com.docker.compose.image" in body["Labels"]:  # compose's own record of the image: the new one
            body["Labels"]["com.docker.compose.image"] = new_image
        new = None
        try:
            new = self.d.post("/containers/create", body, name=name)["Id"]
            self.d.post(f"/containers/{new}/start")
            ok = self.healthy(new)
        except Exception:
            log.exception("%s: the new container didn't start", svc)
            ok = False
        if not ok:  # the old one comes back
            if new:
                self.d.delete(f"/containers/{new}", force="1")
            self.d.post(f"/containers/{old}/rename", name=name)
            self.d.post(f"/containers/{old}/start")
            if drained and owner_paused is False:
                self.resume(svc)
            log.error("%s: the new build isn't healthy: back on the previous one", svc)
            return "rolled back"
        self.d.delete(f"/containers/{old}")
        for tag in old_image.get("RepoTags") or []:  # its worker-<version> tag, so the old image can go
            if tag != ref:
                self.d.delete(f"/images/{quote(tag, safe='')}")
        self.d.delete(f"/images/{info['Image']}")  # refused while another container uses it: fine
        if drained and owner_paused is False:
            self.resume(svc)
        log.info("%s: updated", svc)
        return "updated"

    def prefetch(self) -> None:
        """Following the host: download each service's `stable` ahead of time, so switching needs no download."""
        for svc, summary in self.containers().items():
            if svc in self.services:
                ref = self.d.get(f"/containers/{summary['Id']}/json")["Config"]["Image"]
                try:
                    self.d.prefetch(ref)
                except Exception as exc:
                    log.warning("%s: couldn't download %s ahead (%s)", svc, ref, str(exc)[:200])

    def check(self) -> dict[str, str]:
        if self.follow:
            self.wanted = self.follow()
        found, out = self.containers(), {}
        for svc in self.services:
            if svc not in found:
                continue
            try:
                out[svc] = self.update(svc, found[svc])
            except Exception as exc:  # a registry hiccup, Docker busy: next round
                log.warning("%s: no update this round (%s: %s)", svc, type(exc).__name__, str(exc)[:200])
                out[svc] = "error"
        return out


def summary(result: dict[str, str], services: list[str]) -> str:
    """One line for a round: the main loop prints it when it changes, and at least every 10 minutes."""
    missing = [s for s in services if s not in result]
    if all(v == "current" for v in result.values()):
        line = f"all current ({len(result)} checked)"
    else:
        line = ", ".join(f"{k} {v}" for k, v in result.items())
    return line + (f"; not running here: {', '.join(missing)}" if missing else "")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s updater %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per Docker call would bury the updates
    env = os.environ
    if env.get("UPDATES", "on").strip().lower() in ("off", "false", "0", "no"):
        log.info(
            "updates are off (UPDATES=off): this machine stays on the build it runs; `fog update` updates it by hand"
        )
        while True:
            time.sleep(3600)
    updater = Updater(
        Docker(),
        env["UPDATE_PROJECT"],
        [s.strip() for s in env.get("UPDATE_SERVICES", "").split(",") if s.strip()],
        drain=pairs(env.get("UPDATE_DRAIN", "")),
        stop_s={k: int(v) for k, v in pairs(env.get("UPDATE_STOP_S", "")).items()},
        drain_max_s=float(env.get("UPDATE_DRAIN_MAX_S", "900")),
    )
    follow_url = env.get("UPDATE_FOLLOW", "").strip()
    if follow_url:
        updater.follow = host_version(follow_url)
    interval = float(env.get("UPDATE_INTERVAL_S", "120"))
    prefetch_s = float(env.get("UPDATE_PREFETCH_S", "120"))
    leader = f"the host ({follow_url})" if follow_url else "stable"
    log.info("%s: %s follow %s, every %.0f s", updater.project, ", ".join(updater.services), leader, interval)
    time.sleep(30)  # let the stack settle after a start
    last_line, last_prefetch, said = "", float("-inf"), 0.0
    while True:
        if follow_url and time.monotonic() - last_prefetch >= prefetch_s:
            updater.prefetch()
            last_prefetch = time.monotonic()
        line = summary(updater.check(), updater.services)
        if follow_url and updater.wanted:
            line += f" (host expects worker {updater.wanted[:7]})"
        if line != last_line or time.monotonic() - said >= 600:  # changes at once, and a sign of life every 10 min
            log.info("%s", line)
            last_line, said = line, time.monotonic()
        time.sleep(interval * random.uniform(0.85, 1.15))


def host_version(url: str):
    """Asks the host's join desk which worker version its orchestrator expects (None: no answer, or a local build)."""
    client = httpx.Client(timeout=5, trust_env=False)

    def ask() -> str | None:
        try:
            r = client.get(url)
            r.raise_for_status()
            return r.json().get("worker_version") or None
        except (httpx.HTTPError, ValueError) as exc:
            log.debug("the host doesn't answer (%s)", type(exc).__name__)
            return None

    return ask


if __name__ == "__main__":
    main()

"""Updates without Docker: the updater against a fake engine and fake worker control APIs, the orchestrator's release
gate, and a laptop's drain ending with the next session."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from pyfac_fog.updater import Updater, create_body, split_ref

PROJECT = "pyfac-fog"
REF = "ghcr.io/hichwaffles/pyfac-fog-llm:stable"


class FakeDocker:
    """One compose project in memory: containers, images, a registry tag that may have moved."""

    def __init__(self, *, new_image: str | None = "sha256:new", healthy: bool = True):
        self.images = {
            "sha256:old": {
                "Id": "sha256:old",
                "Config": {
                    "Env": ["FOG_BUILD=old", "PATH=/usr/bin"],
                    "Labels": {"org.opencontainers.image.revision": "old"},
                    "Entrypoint": ["python", "-m", "pyfac_fog.agent"],
                },
            }
        }
        self.tags = {REF: "sha256:old"}
        self.registry = new_image  # what `stable` points to upstream
        self.healthy_new = healthy
        self.calls: list[str] = []
        self.containers = {"c-old": self._container("c-old", "pyfac-fog-worker-llm-1", "sha256:old")}
        self.created: dict | None = None

    def _container(self, cid, name, image, running=True):
        return {
            "Id": cid,
            "Name": "/" + name,
            "Image": image,
            "Config": {
                "Image": REF,
                "Env": ["FOG_BUILD=old", "PATH=/usr/bin", "NODE_NAME=hich-llm"],
                "Labels": {
                    "com.docker.compose.project": PROJECT,
                    "com.docker.compose.service": "worker-llm",
                    "com.docker.compose.image": image,
                    "org.opencontainers.image.revision": "old",
                },
                "Entrypoint": ["python", "-m", "pyfac_fog.agent"],
            },
            "HostConfig": {
                "Binds": None,
                "PortBindings": {"7801/tcp": [{"HostIp": "127.0.0.1", "HostPort": "7801"}]},
                "ReadonlyRootfs": True,
            },
            "NetworkSettings": {"Networks": {"pyfac-fog_default": {"Aliases": ["worker-llm", cid[:12]]}}},
            "State": {"Running": running, "Restarting": False},
            "RestartCount": 0,
        }

    # the Docker API surface the updater uses
    def get(self, path, **params):
        if path == "/containers/json":
            label = json.loads(params["filters"])["label"][0]
            return [
                {"Id": c["Id"], "Labels": c["Config"]["Labels"]}
                for c in self.containers.values()
                if label == f"com.docker.compose.project={c['Config']['Labels']['com.docker.compose.project']}"
            ]
        if path.startswith("/containers/"):
            return self.containers[path.split("/")[2]]
        if path.startswith("/images/"):
            return self.images[path.split("/")[2]]
        raise KeyError(path)

    def post(self, path, body=None, **params):
        self.calls.append(path.rsplit("/", 1)[-1] if "/containers/c-" in path else path)
        if path == "/containers/create":
            self.created = body
            image = self.tags[body["Image"]]
            c = self._container("c-new", params["name"], image, running=False)
            c["Config"] = body
            self.containers["c-new"] = c
            return {"Id": "c-new"}
        cid, action = path.split("/")[2], path.split("/")[3]
        c = self.containers[cid]
        if action == "stop":
            c["State"]["Running"] = False
        elif action == "start":
            c["State"]["Running"] = cid != "c-new" or self.healthy_new
            if cid == "c-new" and not self.healthy_new:
                c["State"]["Health"] = {"Status": "unhealthy"}
        elif action == "rename":
            c["Name"] = "/" + params["name"]
        return None

    def delete(self, path, **params):
        self.calls.append("delete " + path)
        if path.startswith("/containers/"):
            self.containers.pop(path.split("/")[2], None)

    def pull(self, ref):
        self.calls.append("pull " + ref.rsplit(":", 1)[-1] if ref in self.published else "pull")
        image = self.published.get(ref, self.registry)
        if image and image not in self.images:
            self.images[image] = {"Id": image, "Config": {"Env": ["FOG_BUILD=new", "PATH=/usr/bin"]}}
        if image:
            self.tags[ref] = image

    def image_id(self, ref):
        return self.tags[ref]

    # following the host: worker-<version> tags on the registry, looked up and re-tagged here
    published: dict[str, str] = {}

    def local_id(self, ref):
        return self.tags.get(ref)

    def tag(self, source, ref):
        self.calls.append(f"tag {ref.rsplit(':', 1)[-1]}")
        self.tags[ref] = source

    def prefetch(self, ref):
        self.calls.append("prefetch")


class Worker:
    """A worker's control API (pyfac_fog/control.py): /status, /pause, /resume, with tasks that finish over time."""

    def __init__(self, running: int = 0, paused_by: str | None = None):
        self.running, self.paused_by = running, paused_by
        self.log: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["host"] == "127.0.0.1:7801"  # the control API takes only localhost names
        path = request.url.path
        self.log.append(f"{request.method} {path}")
        if path == "/pause":
            self.paused_by = self.paused_by or "updater"
        elif path == "/resume":
            self.paused_by = None
        elif path == "/status" and self.running:
            self.running -= 1  # a task finishes between two looks
            return httpx.Response(
                200,
                json={
                    "paused": bool(self.paused_by),
                    "paused_by": self.paused_by and "laptop",
                    "running": [{"type": "extract"}] * (self.running + 1),
                },
            )
        return httpx.Response(
            200, json={"paused": bool(self.paused_by), "paused_by": self.paused_by and "laptop", "running": []}
        )


def make(docker, worker=None, **kw) -> Updater:
    worker = worker or Worker()
    control = httpx.Client(transport=httpx.MockTransport(worker.handler))
    return Updater(
        docker,
        PROJECT,
        ["worker-llm"],
        drain={"worker-llm": "http://worker-llm:7801"},
        stop_s={"worker-llm": 20},
        control=control,
        sleep=lambda s: None,
        healthy_s=5,
        **kw,
    )


def test_split_ref():
    assert split_ref("ghcr.io/x/pyfac-fog-llm:stable") == ("ghcr.io/x/pyfac-fog-llm", "stable")
    assert split_ref("localhost:5000/x/img") == ("localhost:5000/x/img", "latest")


def test_nothing_happens_when_the_tag_has_not_moved():
    d = FakeDocker(new_image=None)
    w = Worker()
    assert make(d, w).check() == {"worker-llm": "current"}
    assert d.calls == ["pull"] and w.log == []


def test_update_drains_swaps_and_resumes(monkeypatch):
    d, w = FakeDocker(), Worker(running=2)
    u = make(d, w)
    monkeypatch.setattr(u, "healthy", lambda cid, steady_s=30: d.containers[cid]["State"]["Running"])
    assert u.check() == {"worker-llm": "updated"}
    # paused first, waited for its two tasks, resumed once the new container ran
    assert w.log[:2] == ["GET /status", "POST /pause"] and w.log[-1] == "POST /resume"
    assert d.calls.index("stop") < d.calls.index("/containers/create")
    assert list(d.containers) == ["c-new"] and d.containers["c-new"]["Name"] == "/pyfac-fog-worker-llm-1"
    assert "delete /images/sha256:old" in d.calls


def test_the_new_container_drops_what_came_from_the_old_image():
    d = FakeDocker()
    info = d.containers["c-old"]
    body = create_body(info, d.images["sha256:old"]["Config"], REF)
    assert body["Env"] == ["NODE_NAME=hich-llm"]  # FOG_BUILD=old came from the image: gone
    assert "org.opencontainers.image.revision" not in body["Labels"]
    assert body["Labels"]["com.docker.compose.service"] == "worker-llm"
    assert "Entrypoint" not in body  # the image's own, so the new image's applies
    assert body["HostConfig"]["PortBindings"]["7801/tcp"][0]["HostIp"] == "127.0.0.1"
    assert body["NetworkingConfig"] == {"EndpointsConfig": {"pyfac-fog_default": {"Aliases": ["worker-llm"]}}}


def test_compose_label_points_to_the_new_image(monkeypatch):
    d = FakeDocker()
    u = make(d)
    monkeypatch.setattr(u, "healthy", lambda cid, steady_s=30: True)
    u.check()
    assert d.created["Labels"]["com.docker.compose.image"] == "sha256:new"


def test_an_unhealthy_build_rolls_back():
    d, w = FakeDocker(healthy=False), Worker()
    assert make(d, w).check() == {"worker-llm": "rolled back"}
    assert list(d.containers) == ["c-old"]
    old = d.containers["c-old"]
    assert old["Name"] == "/pyfac-fog-worker-llm-1" and old["State"]["Running"]
    assert w.log[-1] == "POST /resume"  # the worker takes work again on the old build


def test_a_pause_its_owner_set_stays(monkeypatch):
    d, w = FakeDocker(), Worker(paused_by="laptop")
    u = make(d, w)
    monkeypatch.setattr(u, "healthy", lambda cid, steady_s=30: True)
    assert u.check() == {"worker-llm": "updated"}
    assert "POST /resume" not in w.log


def test_a_worker_that_does_not_answer_is_swapped_anyway(monkeypatch):
    d = FakeDocker()
    down = httpx.Client(transport=httpx.MockTransport(lambda r: (_ for _ in ()).throw(httpx.ConnectError("no"))))
    u = Updater(
        d,
        PROJECT,
        ["worker-llm"],
        drain={"worker-llm": "http://worker-llm:7801"},
        control=down,
        sleep=lambda s: None,
        healthy_s=5,
    )
    monkeypatch.setattr(u, "healthy", lambda cid, steady_s=30: True)
    monkeypatch.setattr(u, "resume", lambda svc: pytest.fail("never paused, so never resumed"))
    assert u.check() == {"worker-llm": "updated"}


def test_a_pinned_image_is_left_alone():
    d = FakeDocker()
    d.containers["c-old"]["Config"]["Image"] = "ghcr.io/x/y@sha256:abc"
    assert make(d).check() == {"worker-llm": "pinned"} and "pull" not in d.calls


def test_a_registry_error_waits_for_the_next_round():
    d = FakeDocker()
    d.pull = lambda ref: (_ for _ in ()).throw(RuntimeError("pull: 401"))
    assert make(d).check() == {"worker-llm": "error"}
    assert list(d.containers) == ["c-old"]


def test_healthy_waits_for_a_steady_run():
    d = FakeDocker()
    u = make(d)
    d.containers["c-old"]["State"]["Health"] = {"Status": "starting"}
    assert u.healthy("c-old", steady_s=0) is True
    d.containers["c-old"]["RestartCount"] = 1  # a crash loop is not healthy
    assert u.healthy("c-old", steady_s=0) is False


def test_one_line_per_round_also_when_nothing_changed():
    from pyfac_fog.updater import summary

    services = ["status-ui", "worker-embed", "worker-llm"]
    assert summary({"status-ui": "current", "worker-embed": "current", "worker-llm": "current"}, services) == (
        "all current (3 checked)"
    )
    assert summary({"worker-embed": "updated", "worker-llm": "current"}, services) == (
        "worker-embed updated, worker-llm current; not running here: status-ui"
    )


# the orchestrator's side: a laptop on another worker version gets no work; another commit alone changes nothing
def test_worker_gate():
    from orchestrator import qos

    caps = {"task_types": ["extract"], "release": "1" * 40, "worker_version": "a" * 12}
    assert qos.worker_compatible(caps, "") == (caps, None)  # a local build checks nothing
    assert qos.worker_compatible(caps, "a" * 12) == (caps, None), "same worker, whatever the commit"
    marked, why = qos.worker_compatible(caps, "b" * 12)
    assert why and "aaaaaaa" in why and "bbbbbbb" in why and marked["outdated"] == why
    assert qos.worker_compatible({"task_types": ["extract"]}, "b" * 12)[1].startswith("outdated: runs worker unknown")
    node = qos.NodeView(id="n", trust_tier="trusted", capabilities=marked, max_concurrency=1)
    task = qos.TaskView(id="t", type="extract", work_units=1)
    assert qos.supports(node, task) is False
    assert qos.supports(qos.NodeView(id="n", trust_tier="trusted", capabilities=caps, max_concurrency=1), task) is True


# a laptop: a drain from a stopping orchestrator ends with the next session
async def test_drain_ends_when_the_orchestrator_is_back(tmp_path, monkeypatch):
    from test_control import make_agent

    monkeypatch.setenv("FOG_BUILD", "c" * 40)
    monkeypatch.setenv("WORKER_VERSION", "d" * 12)
    agent = make_agent(tmp_path)
    assert agent.capabilities()["release"] == "c" * 40 and agent.status()["release"] == "c" * 40
    assert agent.capabilities()["worker_version"] == "d" * 12 and agent.status()["worker_version"] == "d" * 12
    agent.out = asyncio.Queue()
    agent.paused = True  # what the orchestrator's drain leaves
    task = asyncio.create_task(agent._heartbeats(3600))
    await asyncio.sleep(0.05)
    task.cancel()
    assert agent.paused is False

    agent.pause()  # the owner's pause survives a new session
    task = asyncio.create_task(agent._heartbeats(3600))
    await asyncio.sleep(0.05)
    task.cancel()
    assert agent.paused is True


def test_the_worker_version_covers_the_workers_files_only():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "docker" / "worker_version.py"
    spec = importlib.util.spec_from_file_location("worker_version", path)
    wv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wv)
    version = wv.worker_version()
    assert len(version) == 12 and int(version, 16) >= 0 and wv.worker_version() == version
    listed = {f for f in wv.WORKER_FILES if not f.startswith(":")}
    assert {"pyfac_fog/agent.py", "extractor/core", "docker/Dockerfile"} <= listed
    assert not any(f.startswith(("host", "pyfac_fog/updater", "README")) for f in listed)


# a laptop follows the host: the worker version its orchestrator expects, never ahead of it
WORKER_REPO = REF.rsplit(":", 1)[0]


def following(d: FakeDocker, host_expects: str | None, worker: Worker | None = None) -> Updater:
    d.published = {f"{WORKER_REPO}:worker-v2": "sha256:v2"}
    d.images["sha256:old"]["RepoTags"] = [REF, f"{WORKER_REPO}:worker-v1"]
    d.tags[f"{WORKER_REPO}:worker-v1"] = "sha256:old"
    u = make(d, worker, follow=lambda: host_expects)
    u.healthy = lambda cid, steady_s=30: True
    return u


def test_a_laptop_takes_the_worker_the_host_expects_not_what_stable_says():
    d, w = FakeDocker(new_image="sha256:ahead-of-the-host"), Worker()
    assert following(d, "v2", w).check() == {"worker-llm": "updated"}
    assert "pull worker-v2" in d.calls and "pull" not in d.calls, "stable is never pulled to run"
    assert d.containers["c-new"]["Image"] == "sha256:v2" and d.created["Image"] == REF
    assert d.tags[REF] == "sha256:v2", "compose's own tag names what runs"
    assert f"delete /images/{WORKER_REPO.replace('/', '%2F')}%3Aworker-v1" in d.calls, "the old worker's tag goes"
    assert w.log[-1] == "POST /resume"


def test_a_laptop_on_the_hosts_worker_does_nothing():
    d = FakeDocker()
    d.published = {}
    u = following(d, "v1")
    assert u.check() == {"worker-llm": "current"}
    assert not [c for c in d.calls if c.startswith(("pull", "tag", "stop"))]


def test_no_answer_from_the_host_means_no_change():
    d = FakeDocker()
    assert following(d, None).check() == {"worker-llm": "waiting for the host"}
    assert not [c for c in d.calls if c.startswith(("pull", "tag", "stop"))]


def test_stable_is_downloaded_ahead_without_moving_any_tag():
    d = FakeDocker()
    u = following(d, "v1")
    u.prefetch()
    assert d.calls == ["prefetch"] and d.tags[REF] == "sha256:old"


def test_split_ref_takes_a_digest():
    assert split_ref("ghcr.io/x/y@sha256:abc") == ("ghcr.io/x/y", "sha256:abc")


def test_the_join_desk_says_which_worker_the_host_expects(monkeypatch):
    from host.dashboard import orchestrator

    calls = []

    class Ready:
        def json(self):
            return {"ready": True, "worker_version": "fa48fba16fea", "release": "a" * 40}

    monkeypatch.setattr(orchestrator, "api", lambda method, path: calls.append(path) or Ready())
    monkeypatch.setitem(orchestrator._fleet, "at", float("-inf"))
    assert orchestrator.fleet_version() == {"worker_version": "fa48fba16fea", "release": "a" * 40}
    assert orchestrator.fleet_version()["worker_version"] == "fa48fba16fea"
    assert calls == ["/readyz"], "asked once for a burst of laptops"

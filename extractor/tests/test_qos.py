"""QoS scoring and hard filters (spec 01 §10–§11)."""

from orchestrator.qos import NodeView, TaskView, TypeStats, choose, eligible

NOW = 1_800_000_000.0
CAPS = {
    "task_types": ["ingest", "segment", "extract.*", "embed.*", "summarize.*", "link_*"],
    "documents": {"formats": ["application/pdf"]},
    "llm": {"structured_output": True},
}


def node(id_, tier="trusted", **kw):
    return NodeView(id=id_, trust_tier=tier, capabilities=CAPS, max_concurrency=2, reported_free=2, **kw)


def trained(n: NodeView, task_type: str, *, ok: int, fail: int = 0, ms: float = 1000, units: float = 100):
    st = n.type_stats(task_type)
    for i in range(ok):
        st.record("succeeded", duration_ms=ms, work_units=units, evidence_ratio=1.0, now=NOW - 100 + i)
    for i in range(fail):
        st.record("failed", duration_ms=None, work_units=units, evidence_ratio=None, now=NOW - 10 + i)
    return n


def test_hard_filters():
    task = TaskView(id="t", type="ingest", work_units=1, pii=True, content_type="application/pdf")
    assert eligible(node("a"), task, NOW)
    assert not eligible(node("b", tier="standard"), task, NOW), "PII needs a trusted node"
    assert not eligible(node("c", paused=True), task, NOW), "owner paused the laptop"
    assert not eligible(node("d", battery_level=20, charging=False), task, NOW), "low battery, not charging"
    assert eligible(node("e", battery_level=20, charging=True), task, NOW)
    assert not eligible(
        node("f"), TaskView(id="t", type="ingest", work_units=1, content_type="application/msword"), NOW
    )
    assert not eligible(
        node("g"), TaskView(id="t", type="extract.experience", work_units=1, excluded=frozenset({"g"})), NOW
    )
    busy = node("h")
    busy.active = 2
    assert not eligible(busy, TaskView(id="t", type="extract.experience", work_units=1), NOW)


def test_faster_node_wins_and_cooldown_excludes_flaky():
    task = TaskView(id="t", type="extract.experience", work_units=300)
    fast = trained(node("fast"), "extract.experience", ok=20, ms=2000)
    slow = trained(node("slow"), "extract.experience", ok=20, ms=9000)
    flaky = trained(node("flaky"), "extract.experience", ok=5, fail=3, ms=1500)
    best, ranked = choose([slow, flaky, fast], task, NOW, total_assignments=50)
    assert best.id == "fast"
    assert "flaky" not in [r["node"] for r in ranked], "3 consecutive failures → in cooldown"
    assert ranked[0]["S"] == 1.0 and next(r for r in ranked if r["node"] == "slow")["S"] < 0.5


def test_new_node_gets_explored():
    task = TaskView(id="t", type="extract.skills", work_units=100)
    veteran = trained(node("vet"), "extract.skills", ok=200, ms=3000)
    newbie = node("new")
    best, ranked = choose([veteran, newbie], task, NOW, total_assignments=200)
    explore = {r["node"]: r["explore"] for r in ranked}
    assert explore["new"] > explore["vet"] * 5


def test_affinity_prefers_previous_node_when_otherwise_equal():
    a, b = node("a"), node("b")
    task = TaskView(id="t", type="embed.segment", work_units=1, previous_node="b")
    best, _ = choose([a, b], task, NOW, total_assignments=0, explore_c=0.0)
    assert best.id == "b"


def test_reliability_prior_and_decay():
    st = TypeStats(decayed_at=NOW)
    assert round(st.reliability, 3) == 0.667  # Beta(2,1) prior for a new node
    st.record("failed", duration_ms=None, work_units=1, evidence_ratio=None, now=NOW)
    st.decay(NOW + 86400)
    assert abs(st.fail - 0.5) < 1e-6  # half-life one day


def test_a_node_with_another_embedding_model_gets_no_embedding_task():
    from orchestrator.qos import embedding_compatible, supports

    caps = CAPS | {"task_types": CAPS["task_types"] + ["link_embed"], "embedder": {"model": "other-embed", "dim": 768}}
    narrowed, why = embedding_compatible(caps, "qwen3-embedding:0.6b", 256)
    assert why
    n = NodeView(id="x", trust_tier="trusted", capabilities=narrowed, max_concurrency=1)
    for t in ("embed.segment", "embed.profile", "link_embed"):
        assert not supports(n, TaskView(id="t", type=t, work_units=1)), t
    assert supports(n, TaskView(id="t", type="extract.experience", work_units=1)), "its other work is unaffected"
    same = CAPS | {"embedder": {"model": "qwen3-embedding:0.6b", "dim": 256}}
    assert embedding_compatible(same, "qwen3-embedding:0.6b", 256) == (same, None)
    llm_only = {"task_types": ["extract.*"]}
    assert embedding_compatible(llm_only, "qwen3-embedding:0.6b", 256) == (llm_only, None), "no embedder needed"


def test_laptop_workers_advertise_only_what_they_run():
    from types import SimpleNamespace

    from node.agent import Agent

    def caps(types):
        agent = Agent.__new__(Agent)
        agent.args = SimpleNamespace(
            task_types=types,
            max_concurrency=1,
            model="qwen3:4b",
            embed_model="qwen3-embedding:0.6b",
            simulate_battery=None,
        )
        agent._battery = lambda: None
        agent.embedder = SimpleNamespace(model_id="qwen3-embedding:0.6b", dim=256)
        return agent.capabilities()

    llm = caps("ingest,segment,extract.*,summarize.*,review,link_skills")
    embed = caps("embed.*,link_embed")
    assert "llm" in llm and "documents" in llm and "embedder" not in llm
    assert "embedder" in embed and "llm" not in embed and "documents" not in embed


# ── declared hardware, models and per-laptop scores ──────────────────────────────────────────────────────────────


def hw(vendor=None, vram=0, cores=8, ram=16000, quant="Q4_K_M", model="qwen3:4b"):
    gpu = {"vendor": vendor, "vram_mb": vram} if vendor else {}
    return CAPS | {
        "hardware": {"gpu": gpu, "cpu_cores": cores, "ram_mb": ram},
        "llm": {"model": model, "quantization": quant, "structured_output": True},
    }


def test_a_new_laptop_starts_from_its_declared_hardware():
    from orchestrator.qos import hardware_factor

    task = TaskView(id="t", type="extract.experience", work_units=300)
    gpu = NodeView(id="gpu", trust_tier="trusted", capabilities=hw("nvidia", 8192), max_concurrency=2, reported_free=2)
    cpu = NodeView(id="cpu", trust_tier="trusted", capabilities=hw(), max_concurrency=2, reported_free=2)
    best, ranked = choose([cpu, gpu], task, NOW, total_assignments=0, explore_c=0.0)
    assert best.id == "gpu"
    by = {r["node"]: r for r in ranked}
    assert by["cpu"]["expected_ms"] > 10 * by["gpu"]["expected_ms"], "the LLM on a CPU is an order slower"
    assert hardware_factor(hw("nvidia", 8192, quant="Q8_0"), task.type) < hardware_factor(hw("nvidia", 8192), task.type)
    assert hardware_factor({"task_types": []}, task.type) == 1.0, "a laptop that declares nothing: as before"


def test_measured_speed_overrides_what_a_laptop_declares():
    task = TaskView(id="t", type="extract.experience", work_units=300)
    liar = trained(
        NodeView(id="liar", trust_tier="trusted", capabilities=hw("nvidia", 24000), max_concurrency=2, reported_free=2),
        task.type,
        ok=20,
        ms=20000,
    )
    honest = trained(node("honest"), task.type, ok=20, ms=3000)
    best, _ = choose([liar, honest], task, NOW, total_assignments=40, explore_c=0.0)
    assert best.id == "honest"


def test_switching_quantisation_starts_that_history_again():
    from orchestrator.qos import reconcile_models

    n = trained(
        NodeView(id="n", trust_tier="trusted", capabilities=hw("nvidia", 8192), max_concurrency=1),
        "extract.skills",
        ok=10,
    )
    trained(n, "ingest", ok=10)
    assert n.stats["extract.skills"].model == "qwen3:4b@Q4_K_M"
    n.capabilities = hw("nvidia", 8192, quant="Q8_0")
    assert reconcile_models(n) == ["extract.skills"]
    assert n.stats["extract.skills"].assignments == 0 and n.stats["ingest"].assignments == 10, "CPU work is kept"


def test_an_unvalidated_quantisation_gets_no_llm_task():
    from orchestrator.qos import llm_compatible, supports

    caps, why = llm_compatible(hw("nvidia", 4096, quant="Q2_K"), {"Q4_K_M", "Q8_0"})
    assert why
    n = NodeView(id="x", trust_tier="trusted", capabilities=caps, max_concurrency=1)
    assert not supports(n, TaskView(id="t", type="extract.skills", work_units=1))
    assert supports(n, TaskView(id="t", type="ingest", work_units=1)), "reading files needs no LLM"
    old = CAPS | {"llm": {"model": "qwen3:4b"}}
    assert llm_compatible(old, {"Q4_K_M"}) == (old, None), "an agent that declares none runs the default"


def test_another_build_of_the_embedding_model_gets_no_embedding_task():
    from orchestrator.qos import embedding_compatible

    def emb(digest: str) -> dict:
        return CAPS | {"embedder": {"model": "qwen3-embedding:0.6b", "dim": 256, "digest": digest}}

    abc, other = "abc123456789ffff", "def123456789ffff"
    assert embedding_compatible(emb("sha256:" + abc), "qwen3-embedding:0.6b", 256, abc)[1] is None
    assert embedding_compatible(emb(other), "qwen3-embedding:0.6b", 256, abc)[1]
    assert embedding_compatible(emb(""), "qwen3-embedding:0.6b", 256, abc)[1], "can't say which: none"
    assert embedding_compatible(emb(other), "qwen3-embedding:0.6b", 256, "")[1] is None, "ours unknown: name only"
    full = "sha256:ac6da0dfba84" + "0" * 52
    assert embedding_compatible(emb(full), "qwen3-embedding:0.6b", 256, "ac6da0dfba84")[1] is None, "as Ollama shows it"


def test_a_laptop_that_keeps_dropping_off_doesnt_start_clean():
    from orchestrator.qos import Presence

    steady = node("steady", presence=Presence(expected=500, received=495, sessions=3, drops=0, decayed_at=NOW))
    flaky = node("flaky", presence=Presence(expected=500, received=300, sessions=12, drops=8, decayed_at=NOW))
    task = TaskView(id="t", type="embed.segment", work_units=1)
    best, ranked = choose([flaky, steady], task, NOW, total_assignments=0, explore_c=0.0)
    assert best.id == "steady"
    assert next(r for r in ranked if r["node"] == "flaky")["A"] < 0.5


def test_type_reliability_leans_on_the_laptops_record():
    task = TaskView(id="t", type="summarize.profile", work_units=100)
    good = trained(node("good"), "extract.skills", ok=30)
    bad = trained(node("bad"), "extract.skills", ok=10, fail=1)
    trained(bad, "segment", ok=0, fail=1)
    _, ranked = choose([good, bad], task, NOW + 4000, total_assignments=0, explore_c=0.0)
    by = {r["node"]: r for r in ranked}
    assert by["good"]["R"] > by["bad"]["R"], "neither did this type; the better record counts"


def test_node_scores():
    from orchestrator.qos import node_scores

    t = "extract.skills"

    def mk(id_, caps, ms, ok=20, fail=0):
        node = NodeView(id=id_, trust_tier="trusted", capabilities=caps, max_concurrency=1)
        return trained(node, t, ok=ok, fail=fail, ms=ms)

    a = mk("a", hw("nvidia", 4096), 2000)
    b = mk("b", hw("nvidia", 4096), 2000)
    fast = mk("fast", hw("nvidia", 4096), 1000)
    throttled = mk("throttled", hw("nvidia", 16000), 4000, fail=4)
    q8 = mk("q8", hw("nvidia", 4096, quant="Q8_0"), 500)
    fleet = [a, b, fast, throttled, q8]
    s = {n.id: node_scores(n, fleet) for n in fleet}
    assert s["a"]["performance"] == 50 and s["fast"]["performance"] > 60
    assert s["throttled"]["performance"] < 40
    assert "slower_than_hardware" in s["throttled"]["flags"]
    assert s["throttled"]["reliability"] < s["a"]["reliability"]
    assert s["q8"]["performance"] is None, "no other laptop runs Q8: nothing to compare with"
    alone = node_scores(node("new"), [node("new")])
    assert alone["performance"] is None and 70 <= alone["reliability"] <= 80


def test_declaring_a_bigger_gpu_never_raises_a_laptops_chances():
    task = TaskView(id="t", type="extract.experience", work_units=300)
    plain = NodeView(
        id="plain", trust_tier="trusted", capabilities=hw("nvidia", 4096), max_concurrency=2, reported_free=2
    )
    big = NodeView(id="big", trust_tier="trusted", capabilities=hw("nvidia", 24000), max_concurrency=2, reported_free=2)
    _, ranked = choose([plain, big], task, NOW, total_assignments=0, explore_c=0.0)
    by = {r["node"]: r for r in ranked}
    assert by["big"]["expected_ms"] == by["plain"]["expected_ms"] and by["big"]["S"] == by["plain"]["S"]

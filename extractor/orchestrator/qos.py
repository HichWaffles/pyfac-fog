"""QoS statistics and node scoring (spec 01 §11). Pure: no I/O, fully unit-tested.

score(node, task) = Σ w_k(class) · factor_k  +  exploration  +  affinity  −  failure penalty
factors: R reliability, S speed, L load, A availability, N network, Q quality, F fit, C cost, D locality.

A laptop declares its hardware and the exact models it holds (pyfac-fog). The hardware gives a new laptop a starting
speed estimate that measured tasks replace; the models decide which history applies (a laptop that switches models
or quantisations starts that history again) and which laptops it is compared with. node_scores() sums it all up as
one reliability and one performance score per laptop, for the admin app."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

HALF_LIFE_S = 86400.0

WEIGHTS: dict[str, dict[str, float]] = {
    "document": {"R": 0.25, "S": 0.20, "L": 0.15, "A": 0.10, "N": 0.15, "Q": 0.10, "F": 0.05, "C": 0.00, "D": 0.00},
    "segment": {"R": 0.25, "S": 0.25, "L": 0.10, "A": 0.10, "N": 0.05, "Q": 0.15, "F": 0.10, "C": 0.00, "D": 0.00},
    "extract": {"R": 0.20, "S": 0.15, "L": 0.20, "A": 0.05, "N": 0.05, "Q": 0.20, "F": 0.05, "C": 0.05, "D": 0.05},
    "link": {"R": 0.20, "S": 0.15, "L": 0.10, "A": 0.05, "N": 0.05, "Q": 0.25, "F": 0.15, "C": 0.05, "D": 0.00},
    "summarize": {"R": 0.15, "S": 0.10, "L": 0.10, "A": 0.05, "N": 0.05, "Q": 0.35, "F": 0.15, "C": 0.05, "D": 0.00},
    "embed": {"R": 0.20, "S": 0.25, "L": 0.20, "A": 0.05, "N": 0.10, "Q": 0.05, "F": 0.05, "C": 0.05, "D": 0.05},
    # merge: CPU only and short, so speed, load and the link to the orchestrator decide (the input is the whole job).
    "merge": {"R": 0.25, "S": 0.20, "L": 0.20, "A": 0.10, "N": 0.20, "Q": 0.05, "F": 0.00, "C": 0.00, "D": 0.00},
}


def weight_class(task_type: str) -> str:
    if task_type == "ingest":
        return "document"
    if task_type in ("segment", "one_shot"):
        return "segment"
    if task_type.startswith("extract"):
        return "extract"
    if task_type == "link_skills":
        return "link"
    if task_type.startswith("summarize") or task_type in ("review", "cleanup", "place"):
        return "summarize"
    if task_type == "merge":
        return "merge"
    return "embed"


def ewma(old: float | None, new: float, alpha: float) -> float:
    return new if old is None else (1 - alpha) * old + alpha * new


@dataclass
class TypeStats:
    """Per (node, task type). Mirrors node_stats.stats (JSON)."""

    succ: float = 0.0
    fail: float = 0.0
    decayed_at: float = field(default_factory=time.time)
    throughput: float | None = None  # work units per second
    overhead_ms: float | None = None
    duration_ms: float | None = None
    durations: list[float] = field(default_factory=list)  # last 200, for p95
    first_pass_valid: float = 0.9
    evidence_pass: float = 0.9
    agreement: float = 0.8
    assignments: int = 0
    consecutive_failures: int = 0
    last_failure_at: float | None = None
    cooldown_until: float | None = None
    model: str = ""  # model_key() the history was measured with

    def decay(self, now: float) -> None:
        factor = 0.5 ** ((now - self.decayed_at) / HALF_LIFE_S)
        self.succ *= factor
        self.fail *= factor
        self.decayed_at = now

    @property
    def p95_ms(self) -> float | None:
        if len(self.durations) < 5:
            return None
        ordered = sorted(self.durations)
        return ordered[min(len(ordered) - 1, int(0.95 * len(ordered)))]

    def record(
        self,
        outcome: str,
        *,
        duration_ms: float | None,
        work_units: float,
        evidence_ratio: float | None,
        now: float | None = None,
    ) -> None:
        now = now or time.time()
        self.decay(now)
        self.assignments += 1
        if outcome == "succeeded":
            self.succ += 1
            self.consecutive_failures = 0
            if duration_ms is not None:
                self.duration_ms = ewma(self.duration_ms, duration_ms, 0.2)
                self.overhead_ms = ewma(self.overhead_ms, min(duration_ms, 1500.0), 0.05)
                busy = max(duration_ms - (self.overhead_ms or 0), 1.0)
                self.throughput = ewma(self.throughput, work_units / busy * 1000.0, 0.2)
                self.durations = (self.durations + [duration_ms])[-200:]
        elif outcome in ("failed", "timeout", "invalid"):
            self.fail += 1
            self.consecutive_failures += 1
            self.last_failure_at = now
            if self.consecutive_failures >= 2:
                self.cooldown_until = now + min(30 * 2 ** (self.consecutive_failures - 2), 1800)
        if outcome != "cancelled":
            self.first_pass_valid = ewma(self.first_pass_valid, 0.0 if outcome == "invalid" else 1.0, 0.1)
        if evidence_ratio is not None:
            self.evidence_pass = ewma(self.evidence_pass, evidence_ratio, 0.1)

    @property
    def reliability(self) -> float:
        return (self.succ + 2) / (self.succ + self.fail + 3)

    @property
    def measured(self) -> int:
        """Successful tasks with a duration behind `throughput` (the last 200 at most)."""
        return len(self.durations)


@dataclass
class Presence:
    """Per node, across sessions. Mirrors nodes.presence (JSON). A NodeView's own heartbeat counts cover the current
    session only; they are folded in here when it ends, so a laptop that drops and reconnects keeps its record."""

    expected: float = 0.0  # heartbeats due while connected
    received: float = 0.0
    sessions: float = 0.0
    drops: float = 0.0  # sessions that ended with tasks still running on the laptop
    decayed_at: float = field(default_factory=time.time)

    def decay(self, now: float) -> None:
        factor = 0.5 ** ((now - self.decayed_at) / HALF_LIFE_S)
        self.expected *= factor
        self.received *= factor
        self.sessions *= factor
        self.drops *= factor
        self.decayed_at = now


@dataclass
class NodeView:
    """What the scheduler knows about a live node right now."""

    id: str
    trust_tier: str
    capabilities: dict
    max_concurrency: int
    active: int = 0
    reported_free: int = 1
    util: float = 0.0
    rtt_ms: float = 20.0
    paused: bool = False
    battery_level: float | None = None
    charging: bool | None = None
    expected_heartbeats: int = 1
    received_heartbeats: int = 1
    heartbeat_jitter: float = 0.0
    stats: dict[str, TypeStats] = field(default_factory=dict)
    presence: Presence = field(default_factory=Presence)

    def type_stats(self, task_type: str) -> TypeStats:
        st = self.stats.get(task_type)
        if st is None:
            st = self.stats[task_type] = TypeStats(model=model_key(self.capabilities, task_type))
        return st

    @property
    def availability(self) -> float:
        """Share of the heartbeats due that arrived, over this session and the earlier ones (prior: 5 of 5)."""
        p = self.presence
        return min(1.0, (p.received + self.received_heartbeats + 5) / (p.expected + self.expected_heartbeats + 5))

    @property
    def drop_rate(self) -> float:
        p = self.presence
        return p.drops / (p.sessions + 1)

    @property
    def reliability(self) -> float:
        """Successes over all task types (Beta prior 2 of 3, as per type)."""
        succ = sum(s.succ for s in self.stats.values())
        fail = sum(s.fail for s in self.stats.values())
        return (succ + 2) / (succ + fail + 3)

    @property
    def free_slots(self) -> int:
        return max(0, min(self.reported_free, self.max_concurrency - self.active))


@dataclass
class TaskView:
    id: str
    type: str
    work_units: float
    pii: bool = False
    content_type: str | None = None
    excluded: frozenset[str] = frozenset()
    previous_node: str | None = None  # node that ran the previous step of the same segment (affinity)


def is_embed_type(task_type: str) -> bool:
    return task_type == "link_embed" or task_type.startswith("embed.")


def uses_llm(task_type: str) -> bool:
    return not (is_embed_type(task_type) or task_type in ("ingest", "merge"))


def model_key(caps: dict, task_type: str) -> str:
    """The model behind a task type on this node, down to its quantisation: history and comparisons are per model,
    since a Q8 laptop is slower and better than a Q4 one on the same hardware. '' for CPU-only types."""
    if is_embed_type(task_type):
        m = caps.get("embedder") or {}
    elif uses_llm(task_type):
        m = caps.get("llm") or {}
    else:
        return ""
    if not m.get("model"):
        return ""
    quant = m.get("quantization") or (m.get("digest") or "").removeprefix("sha256:")[:12]
    return f"{m['model']}@{quant}" if quant else str(m["model"])


def reconcile_models(view: NodeView) -> list[str]:
    """Drops the history measured with another model than the one the node now declares. Returns those task types.
    History from before models were declared (model '') is kept and adopted."""
    reset = []
    for ttype, st in list(view.stats.items()):
        key = model_key(view.capabilities, ttype)
        if st.model and st.model != key:
            view.stats[ttype] = TypeStats(model=key)
            reset.append(ttype)
        else:
            st.model = key
    return reset


# What a laptop's declared hardware suggests about its speed, relative to the reference laptop: a 4 GB NVIDIA GPU
# running the Q4_K_M model for LLM work, 8 CPU cores for the rest. Self-reported, so for choosing it can only lower a
# laptop's chances (spec 01 §11: what raises a score is measured): the starting estimate uses min(1, factor), worth
# PRIOR_WEIGHT measured tasks, and measured speed takes over within a few tasks. The full factor only feeds the
# admin app's "vs hardware" figure.
PRIOR_WEIGHT = 3
QUANT_SPEED = {"Q8_0": 0.7, "F16": 0.45, "BF16": 0.45, "Q6_K": 0.8, "Q5_K_M": 0.9, "Q3_K_M": 1.1, "Q3_K_S": 1.15}


def hardware_factor(caps: dict, task_type: str) -> float:
    hw = caps.get("hardware") or {}
    if not hw:
        return 1.0
    if not uses_llm(task_type):
        cores = hw.get("cpu_cores") or 8
        return max(0.25, min(2.0, (cores / 8) ** 0.7))
    gpu = hw.get("gpu") or {}
    vendor, vram = gpu.get("vendor"), gpu.get("vram_mb") or 0
    if vendor == "nvidia" and vram >= 3800:
        f = 1.0 if vram < 7000 else 1.4 if vram < 11000 else 1.8
    elif vendor == "apple":
        f = 0.7 if (hw.get("ram_mb") or 0) < 15000 else 1.0
    else:
        f = 0.08  # the LLM on the CPU: minutes per CV
    quant = ((caps.get("llm") or {}).get("quantization") or "Q4_K_M").upper()
    return max(0.05, min(2.0, f * QUANT_SPEED.get(quant, 1.0)))


def release_compatible(caps: dict, ours: str) -> tuple[dict, str | None]:
    """A laptop on another release (commit) than the orchestrator's gets no task at all (it's marked `outdated`, which
    `supports` honours): with every push to main deployed, laptop and orchestrator always run the same commit. With
    no release of our own (a local build, development), nothing is checked."""
    theirs = str(caps.get("release") or "")
    if not ours or theirs == ours:
        return caps, None
    why = (
        f"outdated: runs release {theirs[:7] or 'unknown'}, the host runs {ours[:7]}; "
        "it gets no work until its updater brings it to the new release"
    )
    return caps | {"outdated": why}, why


def llm_compatible(caps: dict, allowed: set[str]) -> tuple[dict, str | None]:
    """A node whose LLM quantisation is not one we validated gets no LLM task. A node that declares none (agents
    before pyfac-fog) runs the default tag, Q4_K_M."""
    llm = caps.get("llm") or {}
    quant = (llm.get("quantization") or "").upper()
    if not llm or not quant or not allowed or quant in allowed:
        return caps, None
    why = f"LLM quantisation {quant} is not one of {', '.join(sorted(allowed))}: no LLM tasks"
    return caps | {"no_llm": why}, why


def embedding_compatible(caps: dict, model: str, dim: int, digest: str = "") -> tuple[dict, str | None]:
    """A node whose embedding model or size differs from ours gets no embedding task, whatever it advertises: vectors
    from another model cannot be compared with the index, so one such laptop would corrupt every search. The same
    model in another quantisation gives slightly different vectors too: when we know our model's digest, a node must
    declare exactly it. Returns the capabilities (marked `no_embedding` when narrowed, which `supports` honours) and
    why, or None."""
    embedder = caps.get("embedder") or {}
    theirs = (embedder.get("digest") or "").removeprefix("sha256:")
    same_model = embedder.get("model") == model and int(embedder.get("dim") or 0) == dim
    ours = digest.removeprefix("sha256:")
    # Ollama shows the first 12 characters (ollama list, ollama.com): a short EMBED_DIGEST matches as a prefix.
    same_build = not ours or (
        len(ours) >= 12 and len(theirs) >= 12 and (theirs.startswith(ours) or ours.startswith(theirs))
    )
    if same_model and same_build:
        return caps, None
    probe = NodeView(id="", trust_tier="", capabilities=caps, max_concurrency=1)
    if not any(supports(probe, TaskView(id="", type=t, work_units=1)) for t in ("embed.segment", "link_embed")):
        return caps, None
    why = (
        f"embedder {embedder.get('model')}/{embedder.get('dim')} is not {model}/{dim}: no embedding tasks"
        if not same_model
        else f"embedder {model} is another build ({theirs[:12] or 'undeclared'}, ours {digest.removeprefix('sha256:')[:12]}): "
        "no embedding tasks"
    )
    return caps | {"no_embedding": why}, why


def supports(node: NodeView, task: TaskView) -> bool:
    if node.capabilities.get("no_embedding") and is_embed_type(task.type):
        return False
    if node.capabilities.get("no_llm") and uses_llm(task.type):
        return False
    if node.capabilities.get("outdated"):
        return False
    types = node.capabilities.get("task_types", [])
    return any(task.type == t or (t.endswith("*") and task.type.startswith(t[:-1])) for t in types)


def eligible(node: NodeView, task: TaskView, now: float, min_battery: float = 30.0) -> bool:
    """Hard filters (spec 01 §10.3, README §10.1)."""
    if node.paused or node.free_slots <= 0 or node.id in task.excluded or not supports(node, task):
        return False
    st = node.stats.get(task.type)
    if st and st.cooldown_until and st.cooldown_until > now:
        return False
    if task.pii and node.trust_tier != "trusted":
        return False
    if node.battery_level is not None and node.charging is False and node.battery_level < min_battery:
        return False
    if task.type == "ingest":
        docs = node.capabilities.get("documents") or {}
        if task.content_type and task.content_type not in docs.get("formats", []):
            return False
    return True


DEFAULT_FLEET_TP = {"document": 1.0, "embed": 20.0, "merge": 50.0}  # work units per second, before any history


def hedge_after_ms(node: NodeView | None, task: TaskView, floor_ms: float) -> float:
    """When a running primary attempt counts as slow (spec 01 §10.5): its node's p95 for the type, else 2 × d̂;
    never earlier than floor_ms."""
    st = node.stats.get(task.type) if node else None
    limit = st.p95_ms if st else None
    if limit is None and node is not None:
        limit = 2 * expected_ms(node, task, DEFAULT_FLEET_TP.get(weight_class(task.type), 40.0), 300.0)
    return max(floor_ms, limit or 0.0)


def expected_throughput(node: NodeView, task_type: str, reference: float) -> float:
    """Measured throughput, blended with what the declared hardware suggests (`reference` × hardware_factor) as if
    that were PRIOR_WEIGHT tasks: a new laptop starts from its hardware, an established one from what it did."""
    prior = reference * min(1.0, hardware_factor(node.capabilities, task_type))
    st = node.stats.get(task_type)
    if not st or not st.throughput:
        return prior or 1.0
    n = st.measured
    return ((n * st.throughput + PRIOR_WEIGHT * prior) / (n + PRIOR_WEIGHT)) or 1.0


def _median(values: list[float]) -> float:
    ordered, mid = sorted(values), len(values) // 2
    return ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def reference_throughput(nodes: list[NodeView], task_type: str, *, capped: bool = True) -> float | None:
    """The fleet's speed at a task type on the reference laptop: the median of each node's measured throughput over
    its hardware factor, so one CPU-only laptop doesn't make every new laptop look slow. Capped (for choosing), a
    factor above 1 counts as 1, so no declaration moves the estimate up. None before any history."""
    factor = (
        (lambda caps: min(1.0, hardware_factor(caps, task_type)))
        if capped
        else (lambda caps: hardware_factor(caps, task_type))
    )
    ratios = [
        st.throughput / factor(n.capabilities)
        for n in nodes
        if (st := n.stats.get(task_type)) and st.throughput and st.measured >= 3
    ]
    return _median(ratios) if ratios else None


def expected_ms(node: NodeView, task: TaskView, fleet_throughput: float, fleet_overhead: float) -> float:
    st = node.stats.get(task.type)
    throughput = expected_throughput(node, task.type, fleet_throughput)
    overhead = st.overhead_ms if st and st.overhead_ms is not None else fleet_overhead
    return overhead + task.work_units / throughput * 1000.0


def factors(node: NodeView, task: TaskView, d_hat: float, d_min: float) -> dict[str, float]:
    st = node.type_stats(task.type)
    q_terms = [(0.4, st.first_pass_valid), (0.3, st.agreement)]
    if not task.type.startswith(("embed", "link_embed", "ingest", "merge")):
        q_terms.append((0.3, st.evidence_pass))
    q = sum(w * v for w, v in q_terms) / sum(w for w, _ in q_terms)
    # Across sessions: a laptop that keeps dropping off doesn't start clean at each reconnect.
    availability = node.availability * (1 - min(1.0, node.heartbeat_jitter)) * (1 - 0.5 * min(1.0, node.drop_rate))
    llm = node.capabilities.get("llm") or {}
    fit = 1.0 if llm.get("structured_output", True) else 0.8
    cost = 1.0 * (0.5 if node.battery_level is not None and node.charging is False else 1.0)
    return {
        # This type's record, leaning on the node's overall one until it has its own (Beta(2,1) when it has none).
        "R": (st.succ + 3 * node.reliability) / (st.succ + st.fail + 3),
        "S": min(1.0, d_min / d_hat) if d_hat > 0 else 1.0,
        "L": (1 - node.active / max(1, node.max_concurrency)) * (1 - 0.5 * node.util),
        "A": max(0.0, availability),
        "N": 1 / (1 + node.rtt_ms / 100),
        "Q": q,
        "F": fit,
        "C": cost,
        "D": 1.0,
    }


def score(
    node: NodeView,
    task: TaskView,
    d_hat: float,
    d_min: float,
    total_assignments: int,
    now: float,
    explore_c: float = 0.1,
    affinity_bonus: float = 0.10,
) -> tuple[float, dict[str, float]]:
    w = WEIGHTS[weight_class(task.type)]
    f = factors(node, task, d_hat, d_min)
    base = sum(w[k] * f[k] for k in w)
    st = node.type_stats(task.type)
    explore = explore_c * math.sqrt(math.log(1 + total_assignments) / (1 + st.assignments))
    recent = st.last_failure_at is not None and now - st.last_failure_at < 3600
    penalty = min(0.6, 0.15 * st.consecutive_failures) if recent else 0.0
    affinity = affinity_bonus if task.previous_node == node.id else 0.0
    total = base + explore + affinity - penalty
    return total, f | {
        "base": round(base, 4),
        "explore": round(explore, 4),
        "affinity": affinity,
        "penalty": round(penalty, 4),
    }


def choose(
    nodes: list[NodeView],
    task: TaskView,
    now: float,
    *,
    total_assignments: int,
    explore_c: float = 0.1,
    affinity_bonus: float = 0.10,
    min_battery: float = 30.0,
) -> tuple[NodeView | None, list[dict]]:
    """Best eligible node and the ranked breakdown (for /admin/decisions)."""
    candidates = [n for n in nodes if eligible(n, task, now, min_battery)]
    if not candidates:
        return None, []
    all_stats = [n.stats.get(task.type) for n in nodes if n.stats.get(task.type)]
    ovh = [s.overhead_ms for s in all_stats if s and s.overhead_ms is not None]
    fleet_ov = sum(ovh) / len(ovh) if ovh else 300.0
    fleet_tp = reference_throughput(nodes, task.type) or DEFAULT_FLEET_TP.get(weight_class(task.type), 40.0)
    d_hats = {n.id: expected_ms(n, task, fleet_tp, fleet_ov) for n in candidates}
    d_min = min(d_hats.values())
    ranked = []
    for n in candidates:
        s, breakdown = score(n, task, d_hats[n.id], d_min, total_assignments, now, explore_c, affinity_bonus)
        ranked.append(
            {
                "node": n.id,
                "score": round(s, 4),
                "expected_ms": round(d_hats[n.id]),
                **{k: round(v, 3) for k, v in breakdown.items()},
            }
        )
    ranked.sort(key=lambda r: -r["score"])
    best = next(n for n in candidates if n.id == ranked[0]["node"])
    return best, ranked


# ── per-laptop scores (admin app) ───────────────────────────────────────────────────────────────────────────────


def _geomean(pairs: list[tuple[float, float]]) -> float | None:
    """Weighted geometric mean of (value, weight)."""
    total = sum(w for _, w in pairs)
    if not total:
        return None
    return math.exp(sum(w * math.log(max(v, 1e-6)) for v, w in pairs) / total)


def node_scores(node: NodeView, fleet: list[NodeView]) -> dict:
    """Two numbers per laptop, 0–100, with what they're made of.

    reliability: 70 % its task success rate (decayed, over every task type), 30 % its presence (heartbeats that
      arrived, less half its rate of dropping off mid-task). A new laptop starts near 77.
    performance: its speed against laptops running the same model, task type by task type, weighted by how many of
      each it did. 50 is the fleet's typical speed; each doubling is ±25. None until it has measured tasks and
      another laptop to compare with.
    vs_hardware: its measured speed over what its declared hardware should give, 1.0 = as declared. Well below 1
      means a busy, throttled or misconfigured laptop (the LLM on the CPU while it declares a GPU)."""
    success = node.reliability
    presence = node.availability * (1 - 0.5 * min(1.0, node.drop_rate))
    reliability = round(100 * (0.7 * success + 0.3 * presence))
    speed, pace, measured = [], [], 0
    compared = [n for n in fleet if n.id != node.id]
    for ttype, st in node.stats.items():
        if not st.throughput or st.measured < 3:
            continue
        measured += st.measured
        peers = [
            s.throughput
            for n in compared
            if (s := n.stats.get(ttype)) and s.throughput and s.measured >= 3 and s.model == st.model
        ]
        if peers:
            speed.append((st.throughput / _median(peers + [st.throughput]), st.measured))
        others = [n for n in compared if (s := n.stats.get(ttype)) and s.throughput and s.measured >= 3]
        if (
            node.capabilities.get("hardware")
            and others
            and (ref := reference_throughput(others + [node], ttype, capped=False))
        ):
            pace.append((st.throughput / (ref * hardware_factor(node.capabilities, ttype)), st.measured))
    rel_speed, vs_hardware = _geomean(speed), _geomean(pace)
    performance = None if rel_speed is None else round(max(0.0, min(100.0, 50 + 25 * math.log2(rel_speed))))
    flags = []
    if vs_hardware is not None and vs_hardware < 0.5 and measured >= 10:
        flags.append("slower_than_hardware")
    if node.drop_rate > 0.3:
        flags.append("drops_off")
    if success < 0.8 and sum(s.succ + s.fail for s in node.stats.values()) >= 10:
        flags.append("fails_often")
    return {
        "reliability": reliability,
        "performance": performance,
        "success_rate": round(success, 3),
        "availability": round(node.availability, 3),
        "drop_rate": round(node.drop_rate, 3),
        "relative_speed": None if rel_speed is None else round(rel_speed, 2),
        "vs_hardware": None if vs_hardware is None else round(vs_hardware, 2),
        "measured_tasks": measured,
        "flags": flags,
    }

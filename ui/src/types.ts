// What the host's server (host/dashboard/) and the laptop workers (pyfac_fog/control.py) answer.
import type { Hardware, Model } from "./lib/format";

export interface Scores {
  reliability?: number | null;
  performance?: number | null;
  success_rate?: number | null;
  availability?: number | null;
  relative_speed?: number | null;
  vs_hardware?: number | null;
  measured_tasks?: number;
  flags?: string[];
}
export interface TypeStats {
  reliability: number;
  throughput: number | null;
  assignments: number;
  consecutive_failures: number;
  cooldown: boolean;
}
export interface LiveNode {
  id: string;
  name: string;
  status: string;
  tier: string;
  active: number;
  max_concurrency: number;
  rtt_ms: number | null;
  paused: boolean;
  battery: { level: number; charging: boolean } | null;
  util: number | null;
  task_types: string[];
  model: Model | null;
  hardware: Hardware | null;
  excluded: string | null;
  scores: Scores;
  stats: Record<string, TypeStats>;
  /** The commit its image was built from, for display. */
  release?: string | null;
  /** A fingerprint of its worker's code; outdated: not the one the host expects, so no work until it updates. */
  worker_version?: string | null;
  outdated?: boolean;
}

export interface Step {
  type: string;
  status: string;
  laptop: string | null;
  ms: number | null;
}
export interface Summary {
  skills: { name: string; linked: boolean }[];
  experience: string[];
  education: string[];
  summary: string;
}
export interface ClassJob {
  id: string;
  file: string;
  status: string;
  phase?: string;
  error?: { code: string; detail?: string } | null;
  steps?: Step[];
  started_at?: string;
  completed_at?: string;
  summary?: Summary | null;
}
export interface ClassState {
  code: string;
  invites_only?: boolean;
  host_ip: string;
  port: number;
  nodes: LiveNode[];
  jobs: ClassJob[];
  error?: string;
  orchestrator: { ready: boolean; release?: string | null } | null;
  release?: string | null;
}

export interface Check {
  ok: boolean;
  ms?: number | null;
  detail?: string | null;
  model?: string;
  backend?: string;
  revision?: number | null;
}
export interface Overview {
  mode: string;
  pipeline_version: string;
  workers_available: boolean;
  release?: string | null;
  worker_version?: string | null;
  jobs: {
    by_status: Record<string, number>;
    oldest_queued_s: number | null;
    oldest_running_s: number | null;
    last_24h: { completed: number; failed: number; last_hour: number; median_minutes: number | null };
    failures_7d: { code: string; n: number; student: boolean }[];
  };
  tasks: { type: string; status: string; count: number; oldest_s: number | null }[];
  nodes: { id: string; name: string; agent_version: string; last_seen_s: number | null; connected: boolean }[];
  health: Record<string, Check>;
}
export interface Ranked {
  node: string;
  name?: string;
  score: number;
  expected_ms: number;
  base: number;
  explore?: number;
  affinity?: number;
  penalty?: number;
  R?: number;
  S?: number;
  L?: number;
  A?: number;
  N?: number;
  Q?: number;
  F?: number;
  C?: number;
  D?: number;
}
/** One thing that came into the orchestrator or went out of it (extractor/orchestrator/traffic.py). */
export interface TrafficEvent {
  seq: number;
  at: number;
  dir: "in" | "out";
  channel: string;
  peer: string;
  what: string;
  status: string | number | null;
  ms: number | null;
  bytes: number | null;
  task: string | null;
  detail: string | null;
  routine: boolean;
}
/** How a laptop is chosen (GET /admin/scoring: orchestrator/qos.py and the settings it runs on). */
export interface Scoring {
  weights: Record<string, Record<string, number>>;
  prior_weight: number;
  half_life_s: number;
  quant_speed: Record<string, number>;
  explore_c: number;
  affinity_bonus: number;
  min_battery: number;
  hedge_types: string[];
  hedge_min_s: number;
  max_attempts: number;
  classes: Record<string, string>;
}
export interface Decision {
  at: number;
  task: string;
  type: string;
  chosen: string;
  chosen_name?: string;
  hedge_of?: string;
  ranked: Ranked[];
}
export interface AdminJob {
  id: string;
  file?: string | null;
  source: string;
  status: string;
  phase: string;
  error_code: string | null;
  created_at: string;
  started_at: string | null;
  completed_at: string | null;
  tasks: number;
  done: number;
  running: number;
  dead: number;
}
export interface AdminState {
  overview?: Overview;
  nodes?: LiveNode[];
  decisions?: Decision[];
  jobs?: AdminJob[];
  errors?: string[];
  code: string;
  invites_only?: boolean;
  host_ip: string;
}

export interface Attempt {
  executor: string;
  laptop: string | null;
  purpose: string;
  outcome: string;
  assigned_at: string;
  acked_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  model: string | null;
  error_code: string | null;
  input_tokens: number | null;
  output_tokens: number | null;
  llm_calls: number | null;
}
export interface Task {
  id: string;
  phase: string;
  type: string;
  segment_id: string | null;
  kind: string;
  status: string;
  depends_on: string[];
  dependency_mode: string;
  priority: number;
  fog_attempts: number;
  local_attempts: number;
  last_error: string | null;
  created_at: string;
  ready_at: string;
  first_started_at: string | null;
  finished_at: string | null;
  attempts: Attempt[];
}
export interface Graph {
  job: {
    id: string;
    file?: string | null;
    status: string;
    phase: string;
    error_code: string | null;
    created_at: string;
    completed_at: string | null;
  };
  tasks: Task[];
  now: number;
}

export interface WorkerStatus {
  name: string;
  role: "llm" | "embed";
  state: string;
  paused: boolean;
  paused_by?: string;
  last_error?: string;
  orchestrator?: string;
  running: { type: string; seconds: number }[];
  done: number;
  failed: number;
  connected_seconds?: number | null;
  battery?: { level: number; charging: boolean } | null;
  min_battery: number;
  cert_expires_in_h?: number | null;
  model?: string;
  embed_model?: string;
  build?: { quantization?: string } | null;
  recent?: { type: string; outcome: string; seconds: number; ago_seconds: number }[];
  agent_version?: string;
  fog_version?: string;
  peers?: number[];
  release?: string | null;
  worker_version?: string | null;
}

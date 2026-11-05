# Spec 01 – Orchestrator

| | |
|---|---|
| **Component** | `resume_extractor/orchestrator/` |
| **Status** | Draft v1 |
| **Depends on** | `core/` (schemas, handlers, validators): see the [README](../README.md) §4–§6 |
| **Specified elsewhere** | Node agent (spec 02), stage handlers and prompts (spec 03), evaluation (spec 04) |

The README describes *what* the system does. This document specifies *how the orchestrator is built*, in enough detail to implement and test it: processes, modules, database schema, state machines, algorithms, wire protocol, APIs, configuration and acceptance criteria.

Key words **MUST**, **SHOULD** and **MAY** are used in their RFC 2119 sense.

---

## Contents

1. [Responsibilities and boundaries](#1-responsibilities-and-boundaries)
2. [Technology stack](#2-technology-stack)
3. [Process model](#3-process-model)
4. [Module layout and interfaces](#4-module-layout-and-interfaces)
5. [Database schema](#5-database-schema)
6. [Pipeline stages as the engine sees them](#6-pipeline-stages-as-the-engine-sees-them)
7. [State machines](#7-state-machines)
8. [DAG engine](#8-dag-engine)
9. [Executors](#9-executors)
10. [Scheduler](#10-scheduler)
11. [QoS tracker](#11-qos-tracker)
12. [Node gateway and wire protocol](#12-node-gateway-and-wire-protocol)
13. [PKI and node identity](#13-pki-and-node-identity)
14. [Result acceptance and validation](#14-result-acceptance-and-validation)
15. [Redaction](#15-redaction)
16. [Ingest and text extraction](#16-ingest-and-text-extraction)
17. [Public, site and admin APIs](#17-public-site-and-admin-apis)
18. [Background loops](#18-background-loops)
19. [Configuration](#19-configuration)
20. [Observability](#20-observability)
21. [Security summary](#21-security-summary)
22. [Testing strategy](#22-testing-strategy)
23. [Milestones and acceptance criteria](#23-milestones-and-acceptance-criteria)

---

## 1. Responsibilities and boundaries

The orchestrator **owns**:

- accepting CVs (the submission queue fed by the pyfac site, §16.0, and the public API) and storing them safely,
- turning each CV into a **job** and driving it through the pipeline to a persisted `CandidateProfile`,
- deciding **where every task runs**: on its own internal workers, on the local/cloud LLM executor, or on a fog node chosen by QoS,
- authenticating nodes, issuing their certificates, and tracking their health and quality,
- validating every task result before it is accepted,
- persisting final profiles and embeddings.

The orchestrator **does not**:

- **parse documents.** Turning the file into text (PDF/DOCX parsing, OCR) is the `ingest` task, the first task of every job, and it runs on a node (§16.2). The orchestrator only checks the file's type from its first bytes and streams the file to the node that was assigned the task. The one exception is the local executor, which can run any handler in-process (§9.3),
- contain prompts or extraction logic: those live in `core/handlers` and are shared with nodes,
- run on nodes: the node agent is a separate program (spec 02),
- serve end users directly. The site submits through the queue and receives status webhooks; other clients use API keys.

**Invariant:** the orchestrator is the single source of truth. Nodes are stateless executors. Everything needed to resume a job after a crash is in Postgres or blob storage.

## 2. Technology stack

| Concern | Choice | Notes |
|---|---|---|
| Language | Python 3.12 | Same runtime as nodes (shared `core`). |
| Web framework | FastAPI + Starlette, served by uvicorn | Three ASGI apps on three ports (§3.2). |
| Validation | Pydantic v2, `pydantic-settings` | All wire and DB JSON goes through Pydantic models. |
| Database | PostgreSQL 17 + `pgvector` | **Postgres only, in both modes.** SQLite isn't supported: the design relies on `SKIP LOCKED`, advisory locks, `LISTEN/NOTIFY` and `vector`. |
| DB access | SQLAlchemy 2.0 Core (async) + `asyncpg` | Core, not ORM: state transitions are explicit conditional `UPDATE`s. |
| Migrations | Alembic | `orchestrator/migrations/`. |
| Blob storage | Own small interface; backends `local`, `s3` (`aioboto3`), `azure` (`azure-storage-blob` aio + `azure-identity`) | |
| Crypto | `cryptography` | CA, CSR handling, ECDSA signatures, Fernet for app-level encryption. |
| Canonical JSON | RFC 8785 (JCS) via `rfc8785` | For anything that is signed. |
| PDF / DOCX / OCR | Not used by orchestrator code. `pymupdf`, `python-docx` and `tesseract` are dependencies of `core/handlers/ingest.py`. They're in the orchestrator image only so the local executor can run that handler (single mode, fallback). | §16.2 |
| HTTP client | `httpx` | Cloud LLM, webhooks. |
| Logging | `structlog` (JSON) | |
| Metrics / tracing | `prometheus-client`, OpenTelemetry SDK (OTLP exporter) | |
| Node protocol | gRPC (`grpcio`, `grpc.aio`) + `grpcio-tools` codegen from `proto/node_gateway.proto` | Bidirectional streaming, native mutual TLS (§12, §13.4) |
| Public HTTPS | Caddy in front of port 8080 (automatic certificates) | The node ports don't need it: gRPC does its own TLS with our CA |
| Tests | `pytest`, `pytest-asyncio`, Postgres in Docker | |

## 3. Process model

### 3.1 Roles

One container image, one Python process. Inside it, components run as asyncio services, enabled by **role**:

| Role | Components | Instances |
|---|---|---|
| `api` | Public API | Any number (stateless) |
| `leader` | DAG engine, scheduler, node gateway, QoS tracker, internal + local executors, background loops | Exactly **one** active at a time |
| `admin` | Admin API | Runs alongside `leader` |

`ROLES` defaults to `api,leader,admin`, so a single process does everything. That's the normal deployment for both modes in v1.

### 3.2 Ports

| Port | App | Reachable from | Auth |
|---|---|---|---|
| `8080` | Public API | Trusted API clients | API key |
| `8443` | gRPC `NodeGateway` | Laptops (internet) | Mutual TLS, client certificate from our CA |
| `8444` | gRPC `Enrollment` | Laptops being enrolled | Server TLS + single-use enrollment token |
| `8082` | Admin API | Internal network / operator VPN only | Admin API key |
| `9090` | `/metrics`, `/healthz`, `/readyz` | Monitoring | None (internal only) |

Only `8443`/`8444` (laptops, gRPC) and `8080` (API clients, behind Caddy) are ever exposed beyond the host. The site doesn't need any orchestrator port: it talks to Azure Blob + Queue and receives webhooks.

### 3.3 Leader election

- At startup, a `leader`-role process opens a **dedicated** DB connection and loops on `SELECT pg_try_advisory_lock(<const>)` every 5 s until it gets the lock.
- Only the lock holder starts the leader components. If that connection drops, the process **MUST** stop leader components at once and go back to trying for the lock. A lost lock means another instance may already be leading.
- Non-leader instances still serve `api` traffic. `/readyz` on a standby reports `leader=false`.
- v1 runs one instance. This mechanism only makes an accidental second instance harmless, and leaves room for hot standby later.

### 3.4 Startup sequence (leader)

1. Run pending Alembic migrations (or refuse to start if `AUTO_MIGRATE=false` and the schema is behind).
2. Acquire the leader lock.
3. **Recovery** (§8.5): reconcile attempts, leases and jobs left over from a previous run.
4. Load QoS stats and node rows into memory.
5. Start the internal and local executors, then the engine, scheduler and background loops.
6. Open the gRPC node ports (8443, 8444) last, so nodes only connect once scheduling is ready.

Shutdown (SIGTERM): stop accepting node connections, send `drain` to every node, wait up to `SHUTDOWN_GRACE_S` (default 20 s) for in-process tasks, flush QoS stats, release the lock. Unfinished attempts are left for recovery.

## 4. Module layout and interfaces

```text
orchestrator/
├── __main__.py            # `python -m orchestrator` → reads ROLES, starts servers
├── settings.py            # pydantic-settings (§19)
├── app/
│   ├── public.py          # /v1/* routers
│   ├── admin.py           # /admin/*
│   ├── deps.py            # auth dependencies, DB session, problem+json errors
│   └── health.py
├── engine/
│   ├── pipeline.py        # stage table (§6), next-stage task builders
│   ├── engine.py          # advance(job), stage policies, cancellation
│   └── recovery.py
├── sched/
│   ├── scheduler.py       # matching loop (§10)
│   ├── priority.py        # task priority formula
│   └── hedging.py
├── qos/
│   ├── stats.py           # NodeTypeStats, update rules
│   ├── score.py           # pure scoring functions
│   └── lifecycle.py       # probation / quarantine / cooldown rules
├── executors/
│   ├── base.py            # Executor protocol
│   ├── internal.py        # deterministic stages
│   ├── local.py           # handlers in-process against the cloud LLM
│   └── fog.py             # dispatch to nodes through the gateway
├── gateway/
│   ├── hub.py             # live connections, send queues
│   ├── protocol.py        # message models (§12)
│   ├── server.py          # grpc.aio servers on 8443 (mTLS) and 8444 (enrollment)
│   └── session.py         # one Session stream per node: Hello/Welcome, dispatch, heartbeats
├── pki/
│   ├── ca.py              # issue / renew certificates
│   ├── signing.py         # orchestrator signing key, node signature verification
│   └── enrollment.py
├── results/
│   ├── accept.py          # acceptance transaction (§14)
│   └── checks.py          # semantic checks registry (wraps core/validate.py)
├── privacy/
│   ├── redact.py          # wraps core/redact.py with per-job maps
│   └── crypto.py          # Fernet helpers for encrypted columns
├── ingest/
│   ├── upload.py          # streaming quarantine upload, limits
│   └── source.py          # streams a job's file to the node holding the ingest attempt
├── storage/
│   ├── db.py              # engine, tables (SQLAlchemy Core)
│   ├── repo_*.py          # one repository per aggregate (jobs, tasks, nodes, profiles…)
│   └── blobs.py           # BlobStore protocol + backends
├── observability/
│   ├── logging.py
│   └── metrics.py
└── migrations/
```

### 4.1 Interfaces with `core`

The orchestrator relies on a **task registry** exported by `core` (spec 03). Each task type is described once:

```python
# core/registry.py
@dataclass(frozen=True)
class TaskSpec:
    type: str                                   # "segment", "extract.experience", ...
    kind: Literal["internal", "document", "llm", "embed"]
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Callable[[BaseModel, Context], Awaitable[BaseModel]] | None   # None for internal
    pii: bool                                   # input contains unredactable PII → trusted only
    min_model_tier: Literal["small", "medium", "large"] | None
    preferred_model_tier: Literal["small", "medium", "large"] | None
    est_output_tokens: int                      # prior, refined by QoS history
    work_units: Callable[[BaseModel], float]    # size of one task, for the QoS speed model (§11.3)
    checks: Sequence[Check]                     # semantic validators (§14.2)

TASKS: Mapping[str, TaskSpec]
```

`kind` decides where a task can run:

| Kind | Task types | Runs on | Work unit |
|---|---|---|---|
| `internal` | `scan`, `link_prepare`, `link_retrieve`, `finalize_skills`, `persist` | Orchestrator internal executor only (`scan` delegates to the `clamd` sidecar; the others need the ontology tables or write the profile) | — |
| `document` | `ingest` (file → text **and** the LLM split, §6.2) | Trusted nodes with the document toolchain **and** an LLM (the whole file is PII); local executor in single mode | MiB of source file |
| `llm` | `segment`, `one_shot`, `extract.*`, `link_skills`, `summarize.*`, `review` | Nodes; local executor as fallback or in single mode | Estimated tokens (in + out) |
| `embed` | `embed.segment`, `embed.profile`, `link_embed` | Nodes; local executor as fallback or in single mode | Items to embed |
| `compute` | `merge` (decision 2026-10-12) | Trusted nodes (the input holds the CV text); local executor as fallback or in single mode. No model needed | Segments merged |

`Context` gives handlers `llm: LLMClient`, `embedder: Embedder` and `source: SourceReader` and nothing else (README §12). `SourceReader.open() -> AsyncIterator[bytes]` is how `ingest` gets the file. On a node it streams `NodeGateway.FetchSource` (§12.5), and in the local executor it reads the blob store directly. Other handlers never call it.

The orchestrator **MUST NOT** branch on task type anywhere except `engine/pipeline.py` (stage wiring) and `TaskSpec` data. Adding a matter must not touch the scheduler, gateway or QoS code.

## 5. Database schema

Everything lives in the Postgres schema `resume_extractor`. Status columns use `text` + `CHECK` rather than enum types, which keeps migrations simple. Times are `timestamptz`. The DDL below is normative. Alembic revisions must produce it exactly.

```sql
CREATE SCHEMA IF NOT EXISTS resume_extractor;
SET search_path = resume_extractor, public;
CREATE EXTENSION IF NOT EXISTS vector;          -- installed once by an admin

-- ── Clients ─────────────────────────────────────────────────────────────
CREATE TABLE api_clients (
  id              uuid PRIMARY KEY,
  name            text NOT NULL,
  key_hash        bytea NOT NULL UNIQUE,        -- sha256(api_key); keys are 32 random bytes, base64url
  scopes          text[] NOT NULL,              -- 'jobs:write','jobs:read','admin'
  webhook_secret  bytea,                        -- Fernet-encrypted
  callback_hosts  text[] NOT NULL DEFAULT '{}', -- allowlist for callback_url hosts
  created_at      timestamptz NOT NULL DEFAULT now(),
  revoked_at      timestamptz
);

-- ── Jobs ────────────────────────────────────────────────────────────────
CREATE TABLE jobs (
  id                uuid PRIMARY KEY,
  client_id         uuid REFERENCES api_clients(id),
  source            text NOT NULL,                          -- 'pyfac-site' (queue) | 'api' (POST /v1/jobs)
  client_ref        text,                                   -- submitter's opaque reference, e.g. the site user id
  status            text NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
  stage             text,                                   -- current stage name (§6)
  profile           text NOT NULL DEFAULT 'staged' CHECK (profile IN ('staged','one_shot')),
  priority          smallint NOT NULL DEFAULT 5 CHECK (priority BETWEEN 0 AND 9),
  pipeline_version  text NOT NULL,
  schema_version    text NOT NULL,
  source_sha256     bytea NOT NULL,
  blob_key          text NOT NULL,
  original_filename text NOT NULL,
  content_type      text NOT NULL,
  size_bytes        integer NOT NULL,
  page_count        integer,
  region            text,                                   -- data-residency constraint, nullable
  callback_url      text,
  idempotency_key   text,
  deadline_at       timestamptz NOT NULL,
  error_code        text,
  error_detail      text,
  created_at        timestamptz NOT NULL DEFAULT now(),
  started_at        timestamptz,
  completed_at      timestamptz,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  UNIQUE (client_id, idempotency_key)
);
CREATE INDEX jobs_active_idx ON jobs (status) WHERE status IN ('queued','running');
CREATE INDEX jobs_sha_idx    ON jobs (source_sha256, pipeline_version) WHERE status = 'completed';

-- Full extracted text, line-numbered, as returned by the ingest node. PII: application-encrypted.
-- Written when the ingest result is accepted (§14.3), never by the orchestrator itself.
CREATE TABLE job_documents (
  job_id          uuid PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  text_enc        bytea NOT NULL,               -- Fernet(utf-8 numbered text)
  line_count      integer NOT NULL,
  page_count      integer NOT NULL,
  ocr_used        boolean NOT NULL,
  status          text NOT NULL,             -- 'success' | 'partial' (§16.2)
  source_attempt  uuid NOT NULL                 -- which attempt (and so which node) produced it
);

-- Redaction placeholders ↔ real values. PII: application-encrypted.
CREATE TABLE job_secrets (
  job_id          uuid PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  redaction_enc   bytea NOT NULL
);

-- ── Tasks ───────────────────────────────────────────────────────────────
CREATE TABLE tasks (
  id                 text PRIMARY KEY,           -- deterministic, §8.2
  job_id             uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  stage              text NOT NULL,
  type               text NOT NULL,
  segment_id         text,                        -- 'seg_3' for phase B tasks, null otherwise
  ref                jsonb NOT NULL DEFAULT '{}',  -- {"matter": "experience", "lines": [41, 47]}
  depends_on         text[] NOT NULL DEFAULT '{}', -- task ids
  dependency_mode    text NOT NULL DEFAULT 'succeeded' CHECK (dependency_mode IN ('succeeded','finished')),
  kind               text NOT NULL CHECK (kind IN ('internal','document','llm','embed')),
  status             text NOT NULL CHECK (status IN ('pending','ready','leased','running','succeeded','dead','cancelled')),
  priority           integer NOT NULL,
  requirements       jsonb NOT NULL,             -- §10.2
  est_input_tokens   integer NOT NULL DEFAULT 0,
  est_output_tokens  integer NOT NULL DEFAULT 0,
  fog_attempts       smallint NOT NULL DEFAULT 0,
  local_attempts     smallint NOT NULL DEFAULT 0,
  force_local        boolean NOT NULL DEFAULT false,
  excluded_nodes     uuid[] NOT NULL DEFAULT '{}',
  hold_until         timestamptz,                -- backoff / wait-for-better-node
  last_error         text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  ready_at           timestamptz NOT NULL DEFAULT now(),
  first_started_at   timestamptz,
  finished_at        timestamptz
);
CREATE INDEX tasks_ready_idx ON tasks (priority DESC, ready_at) WHERE status = 'ready';
CREATE INDEX tasks_job_idx   ON tasks (job_id, stage);
CREATE INDEX tasks_pending_idx ON tasks (job_id) WHERE status = 'pending';

CREATE TABLE task_payloads (
  task_id            text PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  input              jsonb NOT NULL,             -- unredacted; redaction happens at dispatch
  output             jsonb,                      -- accepted output, already restored
  output_attempt_id  uuid
);

CREATE TABLE task_attempts (
  id                 uuid PRIMARY KEY,
  task_id            text NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  executor           text NOT NULL CHECK (executor IN ('internal','local','node')),
  node_id            uuid REFERENCES nodes(id),
  purpose            text NOT NULL DEFAULT 'primary' CHECK (purpose IN ('primary','hedge','spot_check')),
  outcome            text NOT NULL DEFAULT 'active'
                     CHECK (outcome IN ('active','succeeded','failed','invalid','timeout','cancelled','superseded')),
  assigned_at        timestamptz NOT NULL DEFAULT now(),
  ack_deadline       timestamptz,
  acked_at           timestamptz,
  lease_expires_at   timestamptz,                -- liveness, extended by heartbeats
  exec_deadline      timestamptz,                -- hard cap regardless of heartbeats
  finished_at        timestamptz,
  duration_ms        integer,
  input_tokens       integer,
  output_tokens      integer,
  model              text,
  error_code         text,
  validation_errors  jsonb,                      -- codes and paths only, never content
  result_sha256      bytea,
  node_signature     bytea
);
CREATE INDEX attempts_active_lease_idx ON task_attempts (lease_expires_at) WHERE outcome = 'active';
CREATE INDEX attempts_active_node_idx  ON task_attempts (node_id)          WHERE outcome = 'active';
CREATE INDEX attempts_task_idx         ON task_attempts (task_id);

-- ── Nodes ───────────────────────────────────────────────────────────────
CREATE TABLE nodes (
  id                  uuid PRIMARY KEY,
  display_name        text NOT NULL,
  owner               text,
  region              text NOT NULL,
  trust_tier          text NOT NULL CHECK (trust_tier IN ('trusted','standard','probation')),
  status              text NOT NULL CHECK (status IN ('active','suspect','offline','quarantined','revoked')),
  status_reason       text,
  status_changed_at   timestamptz NOT NULL DEFAULT now(),
  public_key_der      bytea NOT NULL,            -- current key (from latest CSR)
  cert_serial         numeric NOT NULL,
  cert_sha256         bytea NOT NULL,            -- fingerprint of the current certificate
  cert_not_after      timestamptz NOT NULL,
  capabilities        jsonb NOT NULL,            -- README §8.1
  agent_version       text NOT NULL,
  probation_done      integer NOT NULL DEFAULT 0,
  enrolled_at         timestamptz NOT NULL DEFAULT now(),
  last_seen_at        timestamptz
);
-- note: create `nodes` before `task_attempts` in the migration; shown here grouped by topic.

CREATE TABLE enrollment_tokens (
  id            uuid PRIMARY KEY,
  token_hash    bytea NOT NULL UNIQUE,          -- sha256(token)
  trust_tier    text NOT NULL CHECK (trust_tier IN ('trusted','standard','probation')),
  region        text NOT NULL,
  display_name  text NOT NULL,
  owner         text,
  created_by    text NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  used_at       timestamptz,
  used_by_node  uuid REFERENCES nodes(id)
);

CREATE TABLE node_stats (
  node_id               uuid NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  task_type             text NOT NULL,
  succ                  double precision NOT NULL DEFAULT 0,   -- time-decayed counts
  fail                  double precision NOT NULL DEFAULT 0,
  decayed_at            timestamptz NOT NULL DEFAULT now(),
  ewma_throughput       double precision,                      -- work units/s (§4.1: tokens, MiB or items)
  ewma_overhead_ms      double precision,
  ewma_duration_ms      double precision,
  p95_duration_ms       double precision,
  first_pass_valid      double precision NOT NULL DEFAULT 0.9, -- EWMAs with priors
  evidence_pass         double precision NOT NULL DEFAULT 0.9,
  agreement             double precision NOT NULL DEFAULT 0.8,
  assignments           bigint NOT NULL DEFAULT 0,
  consecutive_failures  integer NOT NULL DEFAULT 0,
  last_failure_at       timestamptz,
  cooldown_until        timestamptz,
  updated_at            timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (node_id, task_type)
);

CREATE TABLE node_availability (               -- hourly buckets, for factor A
  node_id     uuid NOT NULL REFERENCES nodes(id) ON DELETE CASCADE,
  hour        timestamptz NOT NULL,
  expected    integer NOT NULL,
  received    integer NOT NULL,
  jitter_ms   double precision,
  PRIMARY KEY (node_id, hour)
);

CREATE TABLE node_events (                     -- audit trail
  id        bigserial PRIMARY KEY,
  node_id   uuid REFERENCES nodes(id) ON DELETE CASCADE,
  at        timestamptz NOT NULL DEFAULT now(),
  kind      text NOT NULL,                     -- enrolled, renewed, status_changed, revoked, promoted, signature_invalid…
  actor     text NOT NULL,                     -- 'system' or admin identity
  detail    jsonb NOT NULL DEFAULT '{}'
);

-- The per-user CV record (current job, file name, upload lock) lives in the pyfac site's database (§17.2).

-- ── Results ─────────────────────────────────────────────────────────────
CREATE TABLE profiles (
  job_id      uuid PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  profile     jsonb NOT NULL,                  -- CandidateProfile
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE profile_skills (                  -- denormalised for SQL filtering
  job_id           uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  name             text NOT NULL,
  explicit         boolean NOT NULL,
  years_estimated  real,
  last_used        text,
  strength         real,
  confidence       real NOT NULL,
  PRIMARY KEY (job_id, name)
);
CREATE INDEX profile_skills_name_idx ON profile_skills (lower(name));

-- Every skill mention exactly as gathered from the CV. Independent of the ontology: when the ontology
-- grows, mentions are relinked (§6.6) and never re-extracted.
CREATE TABLE skill_mentions (
  id             bigserial PRIMARY KEY,
  job_id         uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  surface_form   text NOT NULL,
  normalized     text NOT NULL,                -- core.evidence.normalize_label(surface_form)
  kind           text NOT NULL,                -- technology | competency
  evidence       text NOT NULL,                -- verbatim quote
  context        text NOT NULL,                -- ±160 characters around the evidence
  explicit       boolean NOT NULL,
  confidence     real NOT NULL,
  source_stage   text NOT NULL,
  segment_id     text,
  lines          int4range
);
CREATE INDEX skill_mentions_job_idx  ON skill_mentions (job_id);
CREATE INDEX skill_mentions_norm_idx ON skill_mentions (normalized);

CREATE TABLE embeddings (
  id        bigserial PRIMARY KEY,
  job_id    uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  kind      text NOT NULL CHECK (kind IN ('summary.experience','summary.activity','summary.profile','skill','experience')),
  ref       text NOT NULL,                     -- skill name / experience index / ''
  model     text NOT NULL,
  vec       vector(${EMBED_DIM}) NOT NULL      -- dimension fixed when the migration runs
);
CREATE INDEX embeddings_job_idx ON embeddings (job_id);
CREATE INDEX embeddings_hnsw    ON embeddings USING hnsw (vec vector_cosine_ops);
```

Rules:

- **Every status change is a conditional `UPDATE … WHERE id = $1 AND status = $expected`.** A transition that matches 0 rows lost a race and MUST be treated as a no-op, never retried blindly.
- `task_payloads` and `job_documents` are purged by retention (§18). `profiles`, `profile_skills` and `embeddings` stay until the job is erased.
- Changing `EMBED_DIM` or the embedding model requires a new `pipeline_version` and a migration that adds a new embeddings table (or column). Vectors from different models are never mixed.

### 5.1 Ontology tables

The schema is adapted from talent-matcher's SQLite graph (`modules/phase3/storage.py`) to Postgres. It is shared by all jobs and loaded by an admin command, never by the pipeline.

```sql
CREATE TABLE ontology_revisions (
  id           serial PRIMARY KEY,
  sources      jsonb NOT NULL,           -- [{file, sha256, language, kind: 'esco'|'custom'}]
  stats        jsonb NOT NULL,
  imported_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE concepts (
  uri          text PRIMARY KEY,         -- http://data.europa.eu/esco/skill/… or custom:it:…
  namespace    text NOT NULL CHECK (namespace IN ('esco','custom','external')),
  kind         text NOT NULL,            -- Skill | Knowledge | Competence | Occupation | Group | Reference
  skill_type   text,                     -- ESCO skillType / reuseLevel, when present
  description  jsonb NOT NULL DEFAULT '{}',   -- {lang: text}
  revision_id  integer NOT NULL REFERENCES ontology_revisions(id)
);

CREATE TABLE concept_labels (
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  language     text NOT NULL,            -- en | fr
  label        text NOT NULL,
  label_type   text NOT NULL CHECK (label_type IN ('preferred','alternative','hidden')),
  normalized   text NOT NULL,            -- core.evidence.normalize_label(label)
  PRIMARY KEY (concept_uri, language, label_type, label)
);
CREATE INDEX concept_labels_norm_idx ON concept_labels (normalized);

CREATE TABLE alias_bindings (            -- reviewed local aliases onto existing concepts (e.g. JS → JavaScript)
  normalized   text NOT NULL,
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  language     text,
  source       text NOT NULL,            -- vocabulary file it came from
  PRIMARY KEY (normalized, concept_uri)
);

CREATE TABLE concept_relations (         -- ESCO essential/optional, broader, skill-skill; kept for future matching
  subject      text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  predicate    text NOT NULL,            -- ESSENTIAL_FOR | OPTIONAL_FOR | BROADER | RELATED_SKILL …
  object       text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  PRIMARY KEY (subject, predicate, object)
);

CREATE TABLE concept_embeddings (
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  model        text NOT NULL,
  doc_sha256   bytea NOT NULL,           -- hash of the embedded document; unchanged docs are not re-embedded
  vec          vector(${EMBED_DIM}) NOT NULL,
  PRIMARY KEY (concept_uri, model)
);
CREATE INDEX concept_embeddings_hnsw ON concept_embeddings USING hnsw (vec vector_cosine_ops);

CREATE TABLE link_decisions (
  cache_key    bytea PRIMARY KEY,        -- sha256(validator_version, payload)
  decision     jsonb NOT NULL,
  model        text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);
```

`profile_skills` gains `concept_uri text REFERENCES concepts(uri)`, `link_status text` and `link_method text`, and `profiles` records the `ontology_revision` used.

**Loading** is done by the admin CLI (`python -m orchestrator ontology …`):

- `import --esco <zip> [--esco <zip>…] --custom data/ontology/it_skills.json`: streams the ESCO CSV ZIPs without extracting them, plus the custom vocabulary. The parsing rules are ported from talent-matcher `modules/phase3/esco.py` and `custom.py`: alternative labels are split on newline or pipe; `custom:` ids can never overwrite ESCO URIs; archives whose SHA-256 hasn't changed are skipped. Each import creates a new `ontology_revisions` row.
- `index`: embeds every Skill/Knowledge/Competence concept (about 14 000 for ESCO en+fr plus the local vocabulary). The document embedded is the concept's preferred labels, a bounded list of aliases, and its description. Work is done in batches of 64, either as `embed` tasks at priority 0 on the fleet or with the local embedder (`--local`). Each batch is saved as it completes, so an interrupted run resumes, and concepts whose `doc_sha256` hasn't changed are skipped.

**ESCO linking is always on (decided 2026-10-12).** The orchestrator refuses to start, in both modes, unless an ontology revision is imported **and** `index` has completed for the pinned embedding model. The error names the missing step and the command to run (`python -m orchestrator ontology import …` / `… ontology index`). `/readyz` reports the active ontology revision and index coverage.

## 6. Pipeline structure as the engine sees it

**Decision (2026-10-12):** a job runs in **three phases**, and in the middle phase **every segment of the CV is its own small multi-step job** that moves forward on its own, without waiting for the other segments. This replaces the earlier "stage barrier" model, where every task of a stage had to finish before the next stage started.

```
Phase A: ingest (1 task, one trusted laptop)
  scan ─▶ ingest: file → numbered text → LLM split → self-check
                          │
                          ├─ (split failed) ─▶ segment (split only, another node) ─▶ (dead) ─▶ one_shot
                          ▼
Phase B: one segment job per section / entry, all in parallel, each moving on its own
  seg_1: extract.experience ─▶ embed.segment
  seg_2: extract.experience ─▶ embed.segment
  seg_3: extract.education  ─▶ embed.segment
  seg_4: extract.skills                          (nothing to embed per segment: skills are embedded in phase C)
  seg_5: extract.batch (languages + certifications)
                          │  barrier: every segment job finished (succeeded or failed)
                          ▼
Phase C: finalize (1 chain per CV)
  merge (node) ─▶ link_prepare ─▶ link skills to ESCO (always) ─▶ summarize ×3 ─▶ embed.profile ─▶ persist
```

### 6.1 Task table

| Phase | Task type | Kind | Created | Depends on | When it's `dead` |
|---|---|---|---|---|---|
| A | `scan` | internal | at submission | — | Job `failed`: `malware_detected`, or `scan_unavailable` (fail closed, §16.1a) |
| A | `ingest` | document + llm, `pii` | when `scan` succeeds | `scan` | Job `failed` with the confirmed document error code (§16.3), else `text_extraction_failed` |
| A | `segment` | llm, `pii` | only if `ingest` returns text but `split_failed` | `ingest` | Switch to `one_shot` |
| A | `one_shot` | llm, `pii` | only if `segment` is dead, or the job's `profile=one_shot` | — | Job `failed` (`extraction_failed`) |
| B | `extract.<matter>` / `extract.batch` | llm | one per section or entry, as soon as the split is accepted | — | That segment is `failed`: recorded as `extraction_failed`, its raw lines kept under `other`. The job continues. |
| B | `embed.segment` | embed | with its segment's extract task | the segment's `extract.*` | The segment keeps its data. Its vectors are produced in phase C by `embed.profile` instead. |
| C | `merge` | compute, `pii` | when **every segment job is finished** (the barrier) | all phase B tasks, finished in any state | Job `failed` (`internal_error`). **If every segment failed**, the job is `failed` (`extraction_failed`). |
| C | `link_prepare` | internal | when `merge` succeeds | `merge` | Job `failed` (`internal_error`) |
| C | `link_embed`, `link_skills`, `finalize_skills` | embed / llm / internal | **always**, after `merge` (§6.5); `link_embed`/`link_skills` have 0 tasks when every mention resolved exactly | the previous one | The affected mentions stay `unresolved` with their candidates, and the profile is flagged `linking_incomplete`. The job continues: one failed validation batch shouldn't throw away a whole CV. |
| C | `summarize.experience` / `.activity` / `.profile` | llm | after `merge` (or linking) | `merge` | Empty summary + `summary_failed` flag |
| C | `embed.profile` | embed | after the summaries | all three `summarize.*`, finished in any state | Job `failed` (`embedding_failed`), after the local fallback also failed |
| C | `review` | llm, `pii` | beside `embed.profile`, only with `REVIEW_PROFILES=true` | all three `summarize.*` | The profile is stored without a review, with a `review_failed` warning |
| C | `persist` | internal | after `embed.profile` (and `review`, when there is one) | `embed.profile`, `review` | Job `failed` (`internal_error`) |

### 6.2 Phase A: `ingest`, file → text → split on one laptop

`ingest` is **one task** for a trusted laptop with both the document toolchain and an LLM. The node:

1. downloads the scanned file (`FetchSource`) and verifies its SHA-256;
2. turns it into numbered lines (`core/text/extract.py`: active-content policy, reading order, OCR);
3. runs the **split** with its LLM: one label per line (a matter, `<matter>_start` for an entry's first line, `contact`, or `page_furniture`), in windows of 80 lines; the first window also returns `ResumeGate` and `DocumentMetadata`. Code turns the labels into sections and entries (`core/segmentation.py: split_from_labels`): a run of one label is a section, and a matter that comes back after another label continues the earlier part (`continues`), e.g. a job cut by a page break;
4. **checks its own split** (every label carries its line number, sections valid and in order) and asks again with the problem stated, up to `INGEST_SPLIT_RETRIES` (2) times;
5. returns `{text: ExtractTextOutput, split: SegmentOutput | null, split_error}`.

If the split still fails, the node returns the text anyway with `split_error`. The OCR work is kept, and the orchestrator creates a separate `segment` task (split only), with a different node preferred. If that also dies, the job falls back to `one_shot` (README §12).

Why one task: both steps need a trusted node anyway (they see the whole CV), the text is already in the node's memory, and every job waits on this step, so saving a round trip of the full text matters.

The orchestrator **always re-checks** the split (§14.2), because a node can be buggy or malicious. These are pure number checks, done in microseconds. Then it cuts the lines and creates phase B. It never runs an LLM itself.

**Not-a-CV gate:** the `ResumeGate` decides what happens next.
- `not_resume` with confidence ≥ `GATE_MIN_CONF` (0.80) → the job is `failed` with `not_a_resume`, and no phase B is created.
- `resume` ≥ 0.80 → continue.
- Anything else → continue, with `review_required: true` and the reason added to the profile's warnings.

### 6.3 Phase B: one multi-step job per segment

When the split is accepted, the orchestrator:

- assigns segment ids `seg_1 … seg_n` in line order (one per section, or per entry for experience, education and projects). A continued part joins the earlier segment of its matter, so a segment can hold several line ranges (`Segment.ranges`), and `page_furniture` lines are not extracted;
- groups small sections (`languages`, `certifications`, `awards`, `volunteering`, `publications`, each < `BATCH_MAX_LINES` lines) into `extract.batch` segments of at most `BATCH_MAX_PARTS`;
- puts uncovered lines into an `other` segment;
- creates **all** phase B tasks at once, each with its `segment_id`.

The first step of a segment job is `ready` immediately. Later steps are `pending` until their dependency succeeds.

Steps of a segment job:

1. **`extract.<matter>`**: typed fields plus skill mentions, from that segment's lines only, with the matter's own prompt (`core/prompts/extract/<matter>.md`). The model gives each entry's `first_line`; when one segment holds several jobs, degrees or projects, they become `seg_N`, `seg_N.2`, … each over its own lines. The node self-checks schema and evidence (`core/evidence.py`). It asks the model again once when a part shows more date ranges than entries, and once when a name it copied is not in the lines as written (the value is quoted back). The orchestrator re-checks at acceptance.
2. **`embed.segment`**, for entries (jobs, degrees, projects, certifications, activities): a vector for the entry from its names and its own words. Batched sections and extra entries found inside a segment are embedded in phase C instead. The candidate, skills and summary vectors are made once per CV in phase C.

**Each segment advances independently.** A fast segment can be extracted and embedded while a long one is still being extracted on another laptop. A failed segment never blocks the others.

**Affinity:** a follow-up step prefers the node that ran the previous step of the same segment (score bonus `AFFINITY_BONUS`, 0.10, §11.4). Its model is warm and it has the context, but the step can move anywhere if that node is busy or gone.

### 6.4 Phase C: finalize

Phase C starts when **every segment job is finished** (each segment's last task is `succeeded`, `dead` or `cancelled`). That's the only barrier in the pipeline: merging needs all the pieces.

- `merge` (node, `compute`): assembles the `CandidateProfile`, normalises dates, aggregates skill mentions from every segment, and computes the date range of each segment (for skill years and recency). Input: the numbered text, the accepted split and every succeeded `extract.*` output (or the `one_shot` output), plus the job's reference date so a retry gives the same result. The orchestrator checks the returned profile carries this job's id and source hash.
- `link_prepare` (internal): exact ontology matches and the semantic queries (§6.5 step 1). It stays on the orchestrator because it reads the ontology tables.
- **ESCO skill linking (§6.5) always runs here.** It's done once per CV rather than per segment, so a skill mentioned in five segments ("Python") is linked once, with all its contexts.
- `summarize.*` ×3 in parallel, then `embed.profile` (the `candidate` and `skills` vectors built from the summaries and the skills with their years, the summaries, unlinked skills with their CV context, and any entry vectors not made by an `embed.segment`) and, with `REVIEW_PROFILES=true`, `review` (an LLM checks the profile against the numbered CV; a `major` verdict sets `review_required`), then `persist`.

`link_prepare`, `link_retrieve`, `finalize_skills` and `persist` run on the **internal executor**. They only work on JSON already in the database and on the ontology. Every other task, including `ingest` and `merge`, is dispatched to nodes.

### 6.5 Skill linking (always on)

Skill mentions are mapped onto a shared ontology: **ESCO 1.2.1** (English + French) plus a local IT vocabulary for tools ESCO lacks (`data/ontology/`). The design and its thresholds come from talent-matcher phase 3, which validated them on real CVs from the PYFAC collection. The ontology lives in Postgres (§5.1) and is shared by all jobs.

1. **`link_prepare` (internal): exact linking.** Every surviving `SkillMention` is grouped by `normalize_label(surface_form)` (`core/evidence.py`). Each group is looked up in `concept_labels` ∪ `alias_bindings`, restricted to skill/knowledge/competence concepts. Precedence:
   1. a unique official ESCO **preferred** label → `resolved` (`preferred_label`, confidence 1.0),
   2. otherwise a unique **local preferred** name → `resolved`. ESCO alternative and hidden labels often name *examples* of a broader concept (e.g. PyTorch as an alias of a generic ML concept), so a precise local tool wins over them,
   3. a reviewed **local alias** binding (e.g. `k8s` → Kubernetes) → `resolved` (`local_alias`, 0.95),
   4. a unique ESCO alternative or hidden label → *needs validation* (it may be broader than the mention),
   5. several hits → `ambiguous` (`exact_collision`) → *needs validation*,
   6. no hit → *needs semantic linking*, except mentions of ≤ 3 characters that aren't `kind = technology`, which stay `unresolved` (acronyms need context).

   `link_prepare` writes the list of semantic queries, `"Skill: {label}\nCV context: {±160 chars around the first evidence}"`, as its output.
2. **`link_embed` (embed task):** embeds the queries with the pinned embedding model. The orchestrator then retrieves the top `LINK_TOP_K` (5) concepts per query from `concept_embeddings` (pgvector, cosine) when it builds the next stage's inputs.
3. **`link_skills` (llm task, batches of 8 mentions):** input per mention is `{mention, kind, cv_context, candidates: [{concept_uri, document}]}`, where `document` is the concept's labels, aliases and description. Prompt: `core/prompts/link_validation.md`. The output schema is generated per task so that `concept_uri` is a `Literal` of **only that mention's candidate URIs** (or null): a node can't invent or mistype a URI, and the check in §14.2 enforces it again. **Technology identity rule:** for `kind = technology`, a candidate is offered only if its preferred label, or for `custom:` concepts any label or alias, has the same fingerprint as the mention (normalised, with spaces, `._-` and an ESCO "(computer programming)" qualifier removed). Topic similarity alone can never turn a named tool into a broader activity.
4. **`finalize_skills` (internal):** a link is accepted only for `judgement = equivalent` with `confidence ≥ LINK_MIN_CONF` (0.90). Broader, related, low-confidence and ambiguous decisions leave the skill `unresolved` or `ambiguous`, with the candidates kept in `link_candidates`. **Related concepts never become candidate skills.** Mentions are then merged into `Skill`s, one per resolved concept and one per unresolved normalised label, and the deterministic facts are computed (`first_used`, `last_used`, `years_estimated`, `recency`, `strength`, `evidence_count`, README §4 stage 5).

Validation decisions are cached in `link_decisions`, keyed by `sha256(validator_version, payload)`, with the deciding model stored next to the decision. `link_skills` inputs are built only for mentions without a cached decision, so an identical mention, context and candidate set is never validated twice.

### 6.6 Ontology updates: relink, never re-extract

The ontology grows: new ESCO releases, new entries in `it_skills.json`, reviewed aliases (`Etherum → Ethereum`). **That never requires re-extracting CVs.** What we gather from a CV, the `skill_mentions` rows (§5), is stored independently of any ontology. Links are a separate layer stamped with the `ontology_revision` that produced them.

After `ontology import` creates a new revision (and `ontology index` has embedded the new or changed concepts), the orchestrator creates a **`relink` job** for every completed profile on an older revision. Oldest first, at priority 1 (below every CV job):

1. **`relink.exact`** (internal): re-runs the exact lookup (§6.5 step 1) for every mention against the new labels and aliases. This is pure SQL, milliseconds per profile.
2. **`link_embed` + `link_skills`** (embed / llm, on nodes): only for mentions that are still unresolved or ambiguous, **or** whose current concept or candidates changed in the new revision (labels, description, retired). A mention whose candidate set is unchanged hits the `link_decisions` cache and is not validated again.
3. **`relink.apply`** (internal, one transaction): rebuilds the profile's `skills`, `profile_skills` rows and their deterministic facts, re-embeds only skills whose canonical name changed, sets the profile's `ontology_revision`, and sends a status webhook.

No OCR, no split, no extraction, and no laptop time for the CV itself; only the small linking calls. A relink can never lose data: mentions are read-only, and the previous links stay in place until `relink.apply` commits.

## 7. State machines

### 7.1 Job

```
             create (ingest ok)
                   │
                   ▼
   ┌──────────── queued ────────────┐
   │               │ ingest   │ cancel
   │               │ task leased    ▼
   │               ▼            cancelled
   │            running ──────────▶ cancelled      (DELETE /v1/jobs/{id}, or replaced upload)
   │               │
   │      ┌────────┴─────────┐
   │      ▼                  ▼
   │  completed            failed                   (only the document's fault: not_a_resume, malware, unreadable)
   │  (persist committed)
   │
   └── a failure on our side (deadline, dead step, bug) ──▶ retried ──▶ after JOB_SYSTEM_RETRIES: stalled
```

| From | To | Trigger | Side effects |
|---|---|---|---|
| — | `queued` | Ingest succeeds (§16) | Insert job, insert `ingest` task, `NOTIFY re_tasks`. |
| `queued` | `running` | First attempt of any task is created | `started_at = now()`. |
| `running` | `completed` | `persist` task succeeds (same transaction, §8.4) | `completed_at`; webhook enqueued (site status → `ready`, §17.2). |
| `queued`/`running` | `failed` | **Only a problem with the document** (`STUDENT_FAILURES`: `not_a_resume`, `malware_detected`, `active_content`, `encrypted_document`, `corrupt_document`, `empty_document`, `too_many_pages`, `document_too_long`), or its file lost (`upload_missing`) | Active attempts cancelled; non-terminal tasks → `cancelled`; webhook (the student is told why and can upload again). |
| `queued`/`running` | same, retried | Any other failure: `deadline_at` passed, a dead step (`internal_error`, `extraction_failed`, `embedding_failed`, `scan_unavailable`, `text_extraction_failed`) | **Never reported to the student.** `system_retries += 1`; the dead steps become `ready` again with fresh attempt counts, held for `SYSTEM_RETRY_BASE_S × 2^(n−1)` (max `SYSTEM_RETRY_MAX_S`); the deadline restarts. No webhook: the site keeps showing "taking longer than usual". |
| `queued`/`running` | `stalled` | More than `JOB_SYSTEM_RETRIES` (5) such failures, or a planning error (a bug: retrying can't help) | Logged as an error; active attempts cancelled; nothing deleted; no webhook. `GET /admin/jobs?status=stalled` lists them, `POST /admin/jobs/{id}/retry` resumes one once the cause is fixed. |
| `queued`/`running` | `cancelled` | API cancel, or an `erase` message from the queue (site replacement or deletion) | Same as `failed`. The job's data is then erased. |

`deadline_at = created_at + JOB_DEADLINE_S` (default 3600 s: a safety net for stuck jobs. On 4 GB laptop GPUs a large CV takes 15–30 min under load, and one benchmark job hit a 30-minute deadline while its summaries were queued). **The deadline only counts while something can run the job's tasks** (the orchestrator itself in single mode, a connected node in fog mode): while no worker is up, every active job's deadline moves forward and none fires, so a CV waiting for a laptop is not late. A passed deadline is a failure on our side: the job is retried, not failed.

### 7.2 Task

```
           created ──(has unfinished dependencies)──▶ pending
              │                                          │ all dependencies succeeded
              ▼                                          ▼
   ┌────▶   ready ◀──────────────────────────────────────┘ ────────────────────────────────┐ job cancelled/failed
   │          │ scheduler assigns (attempt created)│
   │          ▼                                    ▼
   │       leased ──(ack timeout)──┐           cancelled
   │          │ ack                │
   │          ▼                    │
   │       running                 │
   │          │                    │
   │   ┌──────┼──────────────┐     │
   │   ▼      ▼              ▼     ▼
   │ (attempt failed:   succeeded  (attempt failed, retries exhausted
   │  retry left)                   on fog AND local)
   └───┘                                │
                                        ▼
                                       dead
```

- `leased` means at least one attempt exists but no node has acknowledged it yet. `running` means at least one acknowledged attempt is active.
- A task can have **two active attempts** (primary + hedge). It becomes `succeeded` as soon as one result is accepted. The other attempt becomes `superseded`.
- Internal tasks skip `leased` and go `ready → running` directly.
- `pending` → `cancelled` when a dependency ends `dead` or `cancelled` (the segment job stops there), except for barrier dependencies (§8.3), which accept any finished state.

### 7.3 Attempt outcomes

| Outcome | Meaning | Counts as failure for QoS? |
|---|---|---|
| `active` | In progress | — |
| `succeeded` | Result accepted | No (success) |
| `failed` | Node reported failure, or executor raised | Yes |
| `invalid` | Result rejected by validation (§14) | Yes, and lowers `Q` |
| `timeout` | Ack timeout, lease expiry or exec deadline | Yes |
| `cancelled` | Orchestrator cancelled it (job cancelled/failed) | No |
| `superseded` | Another attempt of the same task won | No; duration still recorded if a result arrived |

### 7.4 Node

| From | To | Trigger |
|---|---|---|
| — | `active` | Enrollment succeeds |
| `active` | `suspect` | `Session` stream ended, or no heartbeat for 3 × interval |
| `suspect` | `active` | Valid `hello` or heartbeat |
| `suspect` | `offline` | No heartbeat for 6 × interval → its active attempts become `timeout` |
| `offline` | `active` | Valid `hello` after reconnect |
| any but `revoked` | `quarantined` | Lifecycle rule (§11.5) or admin |
| `quarantined` | `active` | Admin `POST /admin/nodes/{id}/reinstate` |
| any | `revoked` | Admin revoke. **Terminal**: the node must re-enroll under a new id. |

Every transition writes a `node_events` row.

## 8. DAG engine

### 8.1 Events

The engine reacts to two Postgres `NOTIFY` channels, plus a periodic sweep as a safety net:

| Channel | Payload | Sent when |
|---|---|---|
| `re_tasks` | — | A task became `ready` (wakes the scheduler) |
| `re_task_done` | `job_id` | A task reached a terminal state (wakes the engine) |

The sweep (every `ENGINE_SWEEP_S`, default 2 s) runs `advance()` for every `running` job, and enforces deadlines. Notifications are an optimisation. Correctness MUST NOT depend on them.

### 8.2 Deterministic task ids

```
task_id = hex(sha256(f"{job_id}:{type}:{segment_id or '-'}:{chunk or '-'}:{schema_version}"))[:32]
```

Tasks are inserted with `INSERT … ON CONFLICT (id) DO NOTHING`. Running `advance()` twice can never create duplicates.

### 8.3 `advance(job_id)`: dependencies instead of stages

Each task row has `depends_on` (task ids) and a `dependency_mode`:
- `succeeded`: the default, used inside a segment job: ready when every dependency `succeeded`;
- `finished`: used by barriers (phase C's `merge`, `embed.profile`): ready when every dependency is in any terminal state.

`advance()` runs when a task of the job reaches a terminal state, and from the sweep:

```python
async def advance(job_id):
    async with db.transaction():
        job = await jobs.lock(job_id)                       # SELECT … FOR UPDATE
        if job.status not in ("queued", "running"):
            return
        tasks = await tasks_repo.for_job(job_id)
        # 1. Phase transitions that create new tasks (deterministic ids, ON CONFLICT DO NOTHING).
        match pipeline.next_step(job, tasks):               # §6.1 table
            case Fail(code, detail):
                return await fail_job(job, code, detail)    # cancels everything, enqueues webhook
            case Create(new_tasks):                         # e.g. phase B after an accepted split,
                await tasks_repo.insert_many(new_tasks)     #      phase C once the barrier is met
        # 2. Release pending tasks whose dependencies are satisfied; cancel those that can never run.
        for t in tasks_repo.pending(job_id):
            deps = [tasks[d] for d in t.depends_on]
            if t.dependency_mode == "finished" and all(d.status in TERMINAL for d in deps):
                await tasks_repo.mark_ready(t)
            elif all(d.status == "succeeded" for d in deps):
                await tasks_repo.mark_ready(t)
            elif any(d.status in ("dead", "cancelled") for d in deps) and t.dependency_mode == "succeeded":
                await tasks_repo.mark_cancelled(t, reason="dependency_failed")
        await jobs.set_phase(job, pipeline.phase(tasks))    # 'ingest' | 'segments' | 'finalize' (for status/UI)
        await db.notify("re_tasks")
```

`next_step` and the input builders are pure, apart from reading earlier outputs (`task_payloads.output`, `job_documents`). They MUST be deterministic, so recovery rebuilds identical tasks. The `persist` task completes the job (§8.4).

Progress per segment is visible in `GET /v1/jobs/{id}` (`segments: [{id, matter, status, steps}]`).

### 8.4 The persist task

`persist` is an internal task, but it **completes the job in the same transaction** that writes `profiles`, `profile_skills` and `embeddings`, marks the task `succeeded` and sets `jobs.status='completed'`. After commit: enqueue the status webhook (§17.1, §17.2).

### 8.5 Recovery (leader startup)

Run once, before scheduling starts:

1. Attempts with `outcome='active'` and `executor IN ('internal','local')` → `failed` with `error_code='orchestrator_restart'`. Those executors lived in the dead process. Then apply the normal retry rule (§9.4) **without** counting them against the local retry budget.
2. Attempts with `executor='node'` stay `active`. Their nodes may still deliver results after reconnecting. Their leases are extended by `RECOVERY_GRACE_S` (default 60 s), and the normal expiry loop takes over after that.
3. Tasks `leased` whose only attempt is not acked → back to `ready`.
4. For every job in `queued` or `running`, call `advance()`.

## 9. Executors

### 9.1 Protocol

```python
class Executor(Protocol):
    name: Literal["internal", "local", "fog"]

    def capacity(self) -> int: ...                         # free slots right now
    async def dispatch(self, a: Assignment) -> None: ...   # non-blocking; result arrives via results.accept()
    async def cancel(self, attempt_id: UUID) -> None: ...

@dataclass(frozen=True)
class Assignment:
    attempt_id: UUID
    task_id: str
    task_type: str
    input: dict            # already redacted if needed
    exec_deadline: datetime
    node_id: UUID | None   # fog only
```

All three executors report results through the **same** `results.accept()` path (§14), so validation, QoS accounting and stage advancement are identical whoever ran the task.

### 9.2 Internal executor

- Runs `scan`, `link_prepare`, `link_retrieve`, `finalize_skills` and `persist`. `scan` streams the file to the `clamd` sidecar without parsing it (§16.1a). The others work on JSON already in the database. None of them parses the document.
- `INTERNAL_CONCURRENCY` (default 2) asyncio workers.
- Never subject to QoS. Retries: up to 2 attempts, then `dead`.

### 9.3 Local executor (single mode, and the fog fallback)

The local executor is the "single server" of README §2. It plays the role of one node built into the orchestrator process.

- Runs any `document`, `llm` or `embed` task in-process with the same `core` handlers the nodes run. It uses `LLMClient` = the cloud LLM, `Embedder` = the configured embedder, and a `SourceReader` that reads the blob store directly.
- `ingest` (PDF parsing, OCR) runs in a `ProcessPoolExecutor(max_workers=CPU_POOL_SIZE)`, never on the event loop, with a per-file limit of `EXTRACT_TIMEOUT_S` (default 120 s) and an address-space limit of 1 GiB per worker.
- `LOCAL_CONCURRENCY` slots (semaphore). Each run is wrapped in `asyncio.timeout(exec_deadline)`.
- **Single mode:** every `document`, `llm` and `embed` task goes here, and the scheduler simply orders tasks by priority.
- **Fog mode:** used only when a task has `force_local=true`, or no node has been eligible for `NO_NODE_FALLBACK_S` (default 30 s), or for spot checks. Two settings control it:
  - `LOCAL_ALLOWED_IN_FOG=false` disables it entirely (pure-fog experiments),
  - `LOCAL_FALLBACK_TYPES` (default: every type **except `ingest`**) limits which task types may fall back. **In fog mode the orchestrator never parses a file or runs OCR.** If no trusted node with `ingest` is online, the job waits for one and fails at its deadline (`deadline_exceeded`) if none appears. Adding `ingest` to the list re-enables the fallback.

  Tasks that can't fall back go straight to `dead` once their fog attempts are exhausted.

### 9.4 Retry rule (all executors)

On an attempt ending in `failed`, `invalid` or `timeout`:

```python
if task.has_other_active_attempt():
    return                                     # a hedge is still running; let it finish
if attempt.error_code in DOCUMENT_ERRORS:      # §16.3: the file is bad, not the node
    return handle_document_error(task, attempt)
if attempt.executor == "node":
    task.excluded_nodes.append(attempt.node_id)
    if task.fog_attempts < MAX_ATTEMPTS and not task.force_local:
        requeue(task, backoff(task.fog_attempts))
    elif LOCAL_ALLOWED_IN_FOG and matches(task.type, LOCAL_FALLBACK_TYPES):
        task.force_local = True; requeue(task, 0)
    else:
        mark_dead(task)
elif attempt.executor == "local":
    if task.local_attempts < LOCAL_MAX_ATTEMPTS:
        requeue(task, backoff(task.local_attempts))
    else:
        mark_dead(task)                        # engine applies the §6.1 rules
```

`backoff(n) = min(30 s, 2 s · 2^(n-1)) · uniform(0.8, 1.2)`, stored as `hold_until`. Attempt counters are incremented **when the attempt is created**, not when it fails.

## 10. Scheduler

### 10.1 Tick

The scheduler runs when `re_tasks` fires, when a node frees a slot, and every `SCHED_TICK_MS` (default 500 ms) regardless.

```python
async def tick():
    ready = await tasks_repo.claim_ready(limit=SCHED_BATCH)   # see below
    snapshot = registry.snapshot()                            # live nodes, free slots, stats (in memory)
    for task in ready:                                        # ordered by priority DESC, ready_at ASC
        decision = choose(task, snapshot)                     # §10.3
        match decision:
            case Internal() | Local():
                await assign(task, executor=decision.executor)
            case Node(node_id):
                await assign(task, executor="fog", node=node_id)
                snapshot.take_slot(node_id)                   # later tasks in this tick see it
            case Hold(until):
                await tasks_repo.hold(task, until)            # wait for a better node
            case NoCapacity():
                break if task.kind == "internal" else continue
```

`claim_ready` reads candidates **without** locking:

```sql
SELECT id, … FROM tasks
WHERE status = 'ready' AND (hold_until IS NULL OR hold_until <= now())
ORDER BY priority DESC, ready_at
LIMIT $1;
```

Each `assign` runs its own short transaction, which keeps the scheduler correct even if a second leader ever overlapped:

```sql
UPDATE tasks
SET status = CASE WHEN $kind = 'internal' THEN 'running' ELSE 'leased' END,
    fog_attempts   = fog_attempts   + ($executor = 'fog')::int,
    local_attempts = local_attempts + ($executor = 'local')::int,
    first_started_at = coalesce(first_started_at, now())
WHERE id = $task_id AND status = 'ready'
RETURNING …;
-- 0 rows → somebody else took it; skip.
INSERT INTO task_attempts (…) VALUES (…);
```

After commit, the executor's `dispatch()` is called. If dispatch to a node fails immediately (connection gone), the attempt becomes `failed` with `error_code='dispatch_failed'`. That failure doesn't count toward QoS reliability, only toward the node's availability.

### 10.2 Task priority and requirements

```
priority = job.priority * 100 + TYPE_BONUS[type] + min(99, age_s // AGING_DIV_S)
TYPE_BONUS = { ingest: 70, segment: 60, one_shot: 60, extract.*: 50, embed.segment: 45, link_embed: 40, link_skills: 40, summarize.*: 30, embed.profile: 20 }
spot checks: priority = 0 (background)
AGING_DIV_S = 10
```

`requirements` is computed from `TaskSpec` and the job at creation time:

```jsonc
{
  "min_context": 6200,              // (est_input_tokens + est_output_tokens) * 1.2
  "pii": true,                      // TaskSpec.pii → only trusted nodes or local
  "min_model_tier": "medium",
  "preferred_model_tier": "medium",
  "region": "tn",                   // from job.region, null = anywhere
  "pipeline_version": "2026.10.0",
  "embed_model": "bge-m3",          // embed tasks only
  "document": {                     // ingest only
    "content_type": "application/pdf",
    "size_bytes": 412331,
    "ocr_languages": ["eng", "fra"]
  }
}
```

Token estimates: `ceil(len(text_chars) / 3.5)` for input, plus prompt overhead from `TaskSpec`. Output estimate: the fleet EWMA for the type, else `TaskSpec.est_output_tokens`. `ingest` has no token estimate: `min_context` doesn't apply, and its work unit is the file size (§4.1).

### 10.3 `choose(task, snapshot)`

1. `kind == internal` → `Internal()` if the internal executor has capacity, else `NoCapacity()`.
2. `MODE == single` or `task.force_local` → `Local()` if it has capacity, else `NoCapacity()`.
3. Candidates = live nodes that pass **every hard filter** (README §10.1), evaluated in this order (cheapest first):
   1. status `active` and `cert_not_after > now()`,
   2. `task.type` matches the node's `task_types` (glob) and `pipeline_version` is supported,
   3. not in `task.excluded_nodes`, not in cooldown (`cooldown_until > now()`),
   4. free slot: `min(reported_free, max_concurrency − active_attempts_known) > 0`, and the node is not `paused` by its owner,
   4b. power: not (`battery.charging == false` and `battery.level < NODE_MIN_BATTERY`). Laptops on low battery take no new work,
   5. `pii` ⇒ `trust_tier == 'trusted'`,
   6. region constraint,
   7. `llm`: `context_tokens ≥ min_context` and model tier ≥ `min_model_tier`. `embed`: `embed_model` equality. `document`: an LLM meeting `min_model_tier` (for the split), the node's `documents.formats` includes the file's content type, and `documents.max_bytes ≥ size_bytes`,
   8. fairness: the node holds < `MAX_SHARE` of this job's tasks in this stage (only applies when the stage has ≥ 4 tasks).
4. No candidates:
   - if the task has been waiting for a node longer than `NO_NODE_FALLBACK_S` and local is allowed → `Local()`,
   - else, if it has waited that long and only `excluded_nodes` could run it, the exclusion is dropped and the best of those nodes gets it again (`MAX_ATTEMPTS` still bounds the retries). Without this, one failed attempt on the only capable laptop left the task waiting for the job deadline (found by the first fog benchmark, 2026-10-13). Not for document errors, which need a *different* executor to confirm them (§16.3),
   - else `Hold(now() + 1 s)`.
5. Score each candidate (§11.4) and take the best. In `SCORING=softmax` mode, sample a candidate with probability `∝ exp(score/τ)` instead.
6. **Wait-for-better:** if `best.score < MIN_SCORE` (default 0.35) and some *busy* node would score ≥ `MIN_SCORE` and the task has waited less than `WAIT_FOR_BETTER_S` (default 10 s) → `Hold(now() + 1 s)`. Otherwise → `Node(best)`.

Complexity is O(tasks × nodes) per tick, which is fine up to a few thousand ready tasks × a few hundred nodes. `SCHED_BATCH` defaults to 200.

### 10.4 Leases and deadlines

Every node attempt has three timers:

| Timer | Value | On expiry |
|---|---|---|
| `ack_deadline` | `assigned_at + ACK_TIMEOUT_S` (5 s) | Attempt `timeout` (`no_ack`); task back to `ready` |
| `lease_expires_at` | refreshed to `now() + 3 × HEARTBEAT_INTERVAL_S` by every heartbeat that lists the attempt | Attempt `timeout` (`lease_expired`) |
| `exec_deadline` | `assigned_at + max(EXEC_MIN_S, EXEC_FACTOR × expected_duration × (1 + attempts already running on the node))`; defaults 600 s and 3. It catches a hung call, not a slow one: a dead or sleeping laptop is caught within 30 s by the heartbeat lease, and job-blocking tasks are hedged. A laptop's slots share one model server, so attempts already there delay this one, and Ollama reloads the model whenever the context size changes | Attempt `timeout` (`exec_deadline`) + `cancel` sent to the node |

`expected_duration` comes from the node's QoS stats for the type (`d̂`, §11.3), or from the fleet average when there's no history.

### 10.5 Hedging

`HEDGE_TYPES` defaults to `ingest, segment, one_shot`, the tasks that block a whole job. Every second, for each running attempt of a hedge type with no hedge yet, where `elapsed > max(HEDGE_MIN_S, p95_duration(node, type))` (or `2 × d̂` without five samples of history; `HEDGE_MIN_S` defaults to 60 s, because `ingest` includes the LLM split and takes 25–70 s on a laptop):

- choose a node with the normal algorithm, excluding the current one,
- if one exists, create an attempt with `purpose='hedge'` (it doesn't increment `fog_attempts`),
- the first accepted result wins; the other attempt is `superseded` and receives `cancel`.

At most one hedge per task. Hedges are not created when the fleet is saturated (free slots < 20 % of the total) or has a single node. The losing attempt's node slot is freed at once.

### 10.6 Spot checks

After a `primary` attempt on a non-trusted node is accepted, with probability `SPOT_CHECK_RATE[tier]` (probation 1.0, standard 0.05) the scheduler creates a `spot_check` attempt of the same task:

- on a different `trusted` node if one is free, else on the local executor (if allowed),
- at priority 0,
- with the same input,
- its result is **never** used for the job. It's only compared with the accepted output (§11.2, agreement) and then discarded.

## 11. QoS tracker

### 11.1 In-memory model

```python
@dataclass
class NodeTypeStats:            # one per (node, task_type); mirrors node_stats
    succ: float = 0.0           # time-decayed counters
    fail: float = 0.0
    decayed_at: float = now()
    ewma_throughput: float | None = None      # work units/s (TaskSpec.work_units)
    ewma_overhead_ms: float | None = None
    ewma_duration_ms: float | None = None
    p95_duration_ms: float | None = None      # from a 200-sample reservoir
    first_pass_valid: float = 0.9
    evidence_pass: float = 0.9
    agreement: float = 0.8
    assignments: int = 0
    consecutive_failures: int = 0
    last_failure_at: float | None = None
    cooldown_until: float | None = None

@dataclass
class NodeLive:                 # in memory only
    conn: Connection | None
    reported_free: int
    util: float                 # max(cpu, gpu) 0..1, self-reported
    rtt_ms: float               # measured by the orchestrator (Session Ping/Pong), EWMA
    heartbeat_intervals: deque[float]  # last 60
```

Stats are written to `node_stats` every `STATS_FLUSH_S` (default 5 s) and on shutdown. Scoring never touches the database.

**Trust in reported metrics:** anything a node reports about itself (utilisation, free slots, capabilities) can be lied about. Each self-reported value can only *lower* a node's chances (`L` uses `min(reported, known)`). Everything that *raises* a score (speed, reliability, quality, RTT) is **measured by the orchestrator**.

**Declared hardware and models (2026-11-03, pyfac-fog):** a laptop declares its GPU, cores and memory, and the exact
build of each model (quantisation, digest), in its capabilities. The hardware gives a new laptop its starting speed
estimate, `reference × min(1, hardware_factor)` worth `PRIOR_WEIGHT` (3) measured tasks, so a declaration can only
lower it (an LLM on the CPU starts slow; a big GPU starts at the fleet's reference, not above it). `reference` is the
fleet's median measured throughput over each node's hardware factor. History is kept per model build
(`TypeStats.model`): a laptop that switches build starts that history again. A laptop whose LLM quantisation is not in
`LLM_QUANTIZATIONS` gets no LLM task; one whose embedding digest differs from ours (`EMBED_DIGEST`, else read from
Ollama at start) gets no embedding task. `R` leans on the node's overall record until a type has its own, and `A`
counts heartbeats and mid-task drops across sessions (`nodes.presence`), so a laptop that keeps dropping off doesn't
start clean at each reconnect. `qos.node_scores` sums it up per laptop for the admin app (`nodes.scores`, every 30 s):
reliability 0–100 (70 % success, 30 % presence), performance 0–100 (50 = the fleet's typical speed on the same build,
±25 per doubling) and measured speed over what the declared hardware should give.

### 11.2 Update rules

On every finished attempt `(node, type)`, except `cancelled`:

```python
decay(stats, now)                             # succ, fail *= 0.5 ** (Δt / HALF_LIFE_S), HALF_LIFE_S = 86400
stats.assignments += 1
if outcome == "succeeded":
    stats.succ += 1
    stats.consecutive_failures = 0
    dur = attempt.duration_ms
    units = spec.work_units(task_input)        # tokens for llm (actual in+out), MiB for document, items for embed
    stats.ewma_duration_ms = ewma(stats.ewma_duration_ms, dur, 0.2)
    stats.ewma_throughput = ewma(stats.ewma_throughput, units / max(dur - overhead_guess, 1) * 1000, 0.2)
    stats.ewma_overhead_ms = ewma(stats.ewma_overhead_ms, min(dur, 1500), 0.05)
    reservoir_add(dur)
elif outcome in ("failed", "timeout", "invalid"):
    stats.fail += 1
    stats.consecutive_failures += 1
    stats.last_failure_at = now
    if stats.consecutive_failures >= 2:
        stats.cooldown_until = now + min(30 * 2 ** (stats.consecutive_failures - 2), 1800)

stats.first_pass_valid = ewma(stats.first_pass_valid, 1.0 if outcome != "invalid" else 0.0, 0.1)
if result had explicit skill mentions:
    stats.evidence_pass = ewma(stats.evidence_pass, passed / total, 0.1)
```

Attempts that failed with `dispatch_failed` or `orchestrator_restart` are excluded, and so are **confirmed** document errors (§16.3). None of these are the node's fault. An *unconfirmed* document error, where another executor then extracted the file successfully, counts as `invalid`.

**Agreement** after a spot check: `agreement = ewma(agreement, similarity(accepted, check), 0.2)`. `similarity` is computed per output type:

- `ingest`: `1 − normalised_edit_distance` between the two texts with line numbers stripped and whitespace collapsed, mapped `[0.9, 1.0] → [0, 1]`. OCR output varies a little between Tesseract versions, so anything under 90 % similar counts as disagreement;
- structured outputs: the fraction of leaf fields that agree, where strings agree if their token-set ratio ≥ 0.85 after normalisation, dates agree if equal to the month, and lists are compared as sets of normalised items with F1;
- summaries: cosine similarity of embeddings, mapped `[0.7, 1.0] → [0, 1]`;
- embeddings: cosine ≥ 0.98 counts as 1, else 0;
- `link_skills`: the fraction of mentions where both runs reach the same outcome, i.e. the same `concept_uri` accepted under the §6.1 rule, or both not accepted.

### 11.3 Factor formulas

All factors are in `[0, 1]`. `t` is the task and `n` the node. "Eligible" means the candidates that passed the hard filters for this decision.

| Factor | Formula |
|---|---|
| `R` | `(succ + 2) / (succ + fail + 3)`: a Beta(2,1) prior, so a brand-new node starts at 0.67. |
| `S` | `d̂(n,t) = overhead + work_units(t) / throughput · 1000`, with fleet averages for missing values. `S = min_eligible(d̂) / d̂(n,t)`. |
| `L` | `(1 − active/max_concurrency) · (1 − 0.5 · util)` |
| `A` | `received/expected` over the last 24 h of `node_availability` (or since enrollment) × `regularity`, where `regularity = 1 − min(1, stdev(intervals) / interval)` |
| `N` | `1 / (1 + rtt_ms / 100)`, × 0.5 if `input_bytes > 256 KB` and `rtt_ms > 200`. For `ingest`, `input_bytes` is the source file size, which is why network has a larger weight for the `document` class. |
| `Q` | `0.4 · first_pass_valid + 0.3 · evidence_pass + 0.3 · agreement`. Terms that don't apply to the task type (e.g. evidence for `ingest` and `embed`) are dropped and the remaining weights rescaled to sum to 1. |
| `F` | `llm`: `tier_fit · ctx_fit · so_fit`, where `tier_fit` = 1 at or above the preferred tier and 0.6 at the minimum tier; `ctx_fit = min(1, context_tokens / (2 · min_context))`; `so_fit` = 1 with native structured output, else 0.8. `document`: 1 if the node's `documents.ocr_languages` covers the requirement's `ocr_languages`, else `0.5 + 0.5 · covered / needed`. `embed`: 1. |
| `C` | `1 − cost / max_eligible(cost)` (1 if all are free), × 0.5 for `power = battery` |
| `D` | 1 same region, 0.6 same country prefix (`tn-*`), 0.3 otherwise; 1 for all nodes if the job has no region |

### 11.4 Score

```python
def score(n, t):
    w = WEIGHTS[weight_class(t.type)]          # document | segment | extract | link | summarize | embed
    base = sum(w[k] * factor[k](n, t) for k in "RSLANQFCD")
    explore = C_EXPLORE * sqrt(log(1 + T[t.type]) / (1 + stats(n, t.type).assignments))
    penalty = min(0.6, 0.15 * recent_consecutive_failures(n, within=3600))
    affinity = AFFINITY_BONUS if n.id == previous_node_of_segment(t) else 0.0   # §6.3, default 0.10
    return base + explore + affinity - penalty
```

Weights are loaded from `QOS_WEIGHTS_FILE`, validated at load (each class sums to 1 ± 0.001) and hot-reloadable through `PUT /admin/qos/weights`. File format:

```yaml
version: 1
explore_c: 0.1
softmax_tau: 0.05
classes:
  document:  { R: 0.25, S: 0.20, L: 0.15, A: 0.10, N: 0.15, Q: 0.10, F: 0.05, C: 0.00, D: 0.00 }
  segment:   { R: 0.25, S: 0.25, L: 0.10, A: 0.10, N: 0.05, Q: 0.15, F: 0.10, C: 0.00, D: 0.00 }
  extract:   { R: 0.20, S: 0.15, L: 0.20, A: 0.05, N: 0.05, Q: 0.20, F: 0.05, C: 0.05, D: 0.05 }
  link:      { R: 0.20, S: 0.15, L: 0.10, A: 0.05, N: 0.05, Q: 0.25, F: 0.15, C: 0.05, D: 0.00 }
  summarize: { R: 0.15, S: 0.10, L: 0.10, A: 0.05, N: 0.05, Q: 0.35, F: 0.15, C: 0.05, D: 0.00 }
  embed:     { R: 0.20, S: 0.25, L: 0.20, A: 0.05, N: 0.10, Q: 0.05, F: 0.05, C: 0.05, D: 0.05 }
```

Each decision logs the winner and the top 3 candidates with their factor breakdowns at `debug` level. The last 1 000 decisions are kept in a ring buffer for `GET /admin/decisions`.

### 11.5 Lifecycle rules

Evaluated after every stats update:

| Rule | Action |
|---|---|
| `tier == probation` and `probation_done ≥ PROBATION_TASKS` and `Q ≥ 0.8` over its types | → `standard` |
| `tier == probation` and `Q < 0.5` after ≥ 10 tasks | → `quarantined` |
| `agreement < AGREEMENT_MIN` (0.6) after ≥ 10 spot checks | → `quarantined` |
| `evidence_pass < 0.5` after ≥ 20 tasks with evidence | → `quarantined` |
| Invalid result signature, even once | → `quarantined` at once, plus an alert |
| Result for an attempt the node does not hold | Rejected; 3 in 10 minutes → `quarantined` |

Promotion to `trusted` is admin-only (`POST /admin/nodes/{id}/promote`).

## 12. Node gateway and wire protocol

**Decision (2026-10-12): gRPC with bidirectional streaming**, replacing the earlier WebSocket design. The contract is **[`proto/node_gateway.proto`](../proto/node_gateway.proto)**, the single source of truth for both sides. Python stubs are generated from it with `grpcio-tools` at build time and never edited.

Why gRPC: nodes must connect outwards (laptops behind NAT), and the orchestrator must push work to the node *it* chose. A WebSocket does that too, but we'd have to hand-write the protocol (message types, validation, keepalive). gRPC also gives us:

- a typed, versioned contract with generated code,
- built-in keepalives, deadlines and flow control,
- **native mutual TLS**: the server verifies node certificates itself and reads them from the call context, so the nginx proxy and forwarded-certificate headers of the earlier design are gone.

A message broker (MQTT, NATS) was considered and rejected. It's one more server to secure, it's built for "first consumer wins" while we pick the node, and Postgres plus leases already give us durability.

### 12.1 Transport

| Port | Service | TLS | Methods |
|---|---|---|---|
| `8443` | `NodeGateway` | **Mutual TLS required**: client certificate issued by our CA | `Renew`, `Session`, `FetchSource` |
| `8444` | `Enrollment` | Server TLS only (a new node has no certificate yet) | `Enroll` |

- Both servers run in the orchestrator process (`grpc.aio`, same event loop as the HTTP API). Their server certificates are issued by **our own CA**, which nodes pin; no public certificate is needed.
- **One `Session` per node:** a bidirectional stream that lives as long as the connection. A new `Session` from the same node aborts the old one (`ABORTED`).
- **Keepalive:**
  - client: `keepalive_time 20 s`, `keepalive_timeout 10 s`, `keepalive_permit_without_calls`;
  - server: `min_ping_interval_without_data 15 s`.

  A laptop that sleeps or loses Wi-Fi is detected by the transport within ~30 s, independently of heartbeats.
- **Message size:** at most 4 MiB in both directions (results ≤ `RESULT_MAX_BYTES`, 2 MiB).
- **Reconnect:** the agent reopens `Session` with exponential backoff (1 s → 60 s, with jitter). Its first message is always `Hello`.
- **No HTTP long-poll fallback** in v1. If a campus or home network blocks HTTP/2 or port 8443, the gRPC ports can move to 443 behind the same host name.

### 12.2 Message envelope

Every `NodeMessage` and `OrchestratorMessage` carries an `id` (uuid, for logs and dedup) and exactly one body (`oneof`). Task inputs and outputs travel as **JSON bytes** (`input_json`, `output_json`). Their schemas are the Pydantic models in `core/schemas`, versioned by `pipeline_version`, so adding a task type never changes the proto. Everything that is signed is signed over the RFC 8785 canonical JSON of the fields listed in §13.3.

### 12.3 Messages

**Node → orchestrator**

| Message | Fields | Notes |
|---|---|---|
| `Hello` | `agent_version`, `capabilities_json`, `in_flight[]` | Must be first. Capabilities may change between sessions. |
| `Heartbeat` | `seq`, `free_slots`, `in_flight[]`, `util{cpu,gpu,ram}`, `battery{level,charging}` (unset without a battery), `paused`, `model_queue` | Every `HEARTBEAT_INTERVAL_S`. Extends the lease of every listed attempt. |
| `Ack` | `attempt_id` | Within `ACK_TIMEOUT_S` of `Assign`. |
| `Result` | `attempt_id`, `task_id`, `output_json`, `usage{input_tokens,output_tokens,model,duration_ms}`, `output_sha256`, `signature` | Signature required (§13.3). |
| `Fail` | `attempt_id`, `code`, `detail` | Executor errors: `model_error`, `output_truncated`, `context_overflow`, `parse_error`, `oom`, `source_unavailable`, `ocr_unavailable`, `cancelled_locally`, `unsupported`, `internal`. Document errors (§16.3): `corrupt_document`, `encrypted_document`, `active_content`, `too_many_pages`, `document_too_long`, `empty_document`. `detail` MUST NOT contain CV content. |
| `Pong` | `nonce` | Reply to `Ping`. |

**Orchestrator → node**

| Message | Fields | Notes |
|---|---|---|
| `Welcome` | `node_id`, `heartbeat_interval_s`, `cert_renew_after`, `cancel[]` | Reply to `Hello`. `cancel` lists in-flight attempts the node must drop (§12.4). |
| `Assign` | `attempt_id`, `task_id`, `type`, `pipeline_version`, `input_json`, `exec_deadline`, `signature`, `traceparent` | Signed (§13.3). `input_json` is already redacted for non-trusted nodes. |
| `Cancel` | `attempt_id`, `reason` | `superseded`, `job_cancelled` or `exec_deadline`. |
| `Ping` | `nonce` | Every 5 s. RTT is measured from it: transport keepalives aren't visible to the application. |
| `Drain` | — | Stop taking work and finish what's running (orchestrator shutdown, admin action). |
| `RenewNeeded` | — | The certificate expires soon. The node must call `Renew`. |

### 12.4 Reconciliation on (re)connect

When a `Hello` arrives, the gateway compares `Hello.in_flight` with the attempts it believes are active on that node:

- active in the DB but **not** listed → `timeout` (`lost_on_reconnect`),
- listed but no longer active in the DB (superseded, cancelled, expired) → listed in `Welcome.cancel`,
- listed and active → the lease is refreshed.

### 12.5 Source file transfer (`ingest`)

The file is **never** put inside an `Assign`: the message would grow by the file's size, and the file would sit in the orchestrator's send buffers. The `Assign` input carries a reference instead:

```jsonc
// Assign.input_json for ingest
{
  "source": {
    "attempt_id": "7f3e…",                     // passed to FetchSource
    "content_type": "application/pdf",
    "size_bytes": 412331,
    "sha256": "9c1d…"                          // the node MUST verify after download
  },
  "limits": { "max_pages": 15, "max_lines": 1500, "max_line_chars": 300 },
  "ocr_languages": ["eng", "fra"],
  "reject_active_content": true
}
```

**`FetchSource(attempt_id, offset)`** is a server-streaming call on the mTLS port:

- The attempt must exist, be `active`, belong to the calling node (from its certificate), and be an attempt of an `ingest` task. Otherwise `NOT_FOUND`, with no hint about why.
- At most `SOURCE_MAX_FETCHES` (3) calls per attempt, so a dropped download can be retried. `offset` resumes where the last one stopped. Each call is logged with the node id.
- The blob is streamed from the `clean` container in chunks of 64 KiB. The first chunk carries `total_size`, `content_type` and `sha256_hex`.
- An active `FetchSource` counts as a heartbeat for that attempt's lease.
- Only the bytes are sent. The original file name never is, since it often contains the candidate's name.

Spot-check and hedge attempts fetch the source through their own attempt id.

### 12.6 Status codes

Calls end with standard gRPC status codes:

| Status | Meaning |
|---|---|
| `UNAUTHENTICATED` | No client certificate, or a certificate whose fingerprint doesn't match the registry |
| `PERMISSION_DENIED` | The node is revoked or quarantined |
| `ABORTED` | The session was replaced by a newer one from the same node |
| `INVALID_ARGUMENT` | Protocol violation: first message isn't `Hello`, a malformed message, a bad signature |
| `FAILED_PRECONDITION` | Agent version not allowed (`AGENT_VERSIONS_ALLOWED`) |
| `NOT_FOUND` | `FetchSource` for an attempt the node doesn't hold |
| `RESOURCE_EXHAUSTED` | Fetch limit reached, or a message over the size limit |
| `UNAVAILABLE` | The orchestrator is shutting down or restarting; reconnect with backoff |

## 13. PKI and node identity

### 13.1 Keys and certificates

| Item | Algorithm | Lifetime | Stored |
|---|---|---|---|
| CA key + cert | ECDSA P-256 | 5 years | Secret file `CA_KEY_PATH` / `CA_CERT_PATH` (mounted Docker secret) |
| Orchestrator signing key | ECDSA P-256 | Rotated yearly. The previous public key stays valid for 7 days. | Secret file `SIGNING_KEY_PATH` |
| Node key | ECDSA P-256, generated on the node | Rotated at every renewal (a new CSR each time) | Node volume only |
| Node certificate | Signed by the CA. `CN = node_id`, SAN `URI:urn:resume-extractor:node:<node_id>`, EKU `clientAuth` | `NODE_CERT_TTL_H` (24 h) | Node volume; the fingerprint is in `nodes.cert_sha256` |

P-256 is used everywhere instead of Ed25519 because every TLS stack, gRPC build and HSM supports it for client certificates.

The CA is implemented in-process with `cryptography` (v1). `step-ca` can replace `pki/ca.py` later behind the same interface (`issue(csr, node_id, ttl) -> cert`).

### 13.2 Enrollment and renewal

**`Enrollment.Enroll`** (port 8444) is the only call that works without a client certificate.

Request `EnrollRequest{token, csr_pem, capabilities_json, agent_version}` → `EnrollResponse{node_id, cert_pem, ca_pem, orchestrator_signing_keys[], heartbeat_interval_s}` (see the proto).

Server steps, in one transaction:

1. `sha256(token)` must match an `enrollment_tokens` row with `used_at IS NULL` and `expires_at > now()`, locked `FOR UPDATE`.
2. The CSR must be a valid P-256 CSR whose signature verifies. Its subject is ignored; the orchestrator sets it.
3. `agent_version` must be in `AGENT_VERSIONS_ALLOWED` and the capabilities must validate.
4. Create the `nodes` row (`status='active'`, the tier and region come from the token, never from the request), issue the certificate, mark the token used, and write `node_events(enrolled)`.

Failures return `UNAUTHENTICATED` with a generic message and log the reason internally. Enrollment is rate-limited to 10 per minute per source IP.

**`NodeGateway.Renew`** (mTLS): `RenewRequest{csr_pem}` → `RenewResponse{cert_pem, not_after}`. Allowed when the current certificate is valid and the node isn't `revoked` or `quarantined`. `cert_sha256`, `cert_serial`, `cert_not_after` and `public_key_der` are updated. The gateway sends `RenewNeeded` once two-thirds of the TTL has elapsed.

### 13.3 Signatures

- **Assign:** `signature = ECDSA-P256-SHA256(signing_key, JCS({attempt_id, task_id, type, pipeline_version, input, exec_deadline}))`, where `input` is the parsed `input_json` and `exec_deadline` is RFC 3339. Nodes verify against `orchestrator_signing_keys` and reject unsigned or wrongly signed work.
- **Result:** the node signs `JCS({"attempt_id", "task_id", "output_sha256"})` with its own key, where `output_sha256 = sha256(JCS(output))`. The orchestrator recomputes `output_sha256` from the received output, then verifies against `nodes.public_key_der`. Any mismatch → attempt `invalid` and the node is quarantined (§11.5).
- `result_sha256` and `node_signature` are stored on the attempt, which makes every accepted result attributable afterwards.

### 13.4 Mutual TLS in the orchestrator

There's no proxy in front of the node ports: the orchestrator's gRPC server does mutual TLS itself.

- Port 8443: `grpc.ssl_server_credentials([(server_key, server_cert)], root_certificates=ca_cert, require_client_auth=True)`. The TLS handshake fails for any client without a certificate from our CA.
- Port 8444 (enrollment only): server TLS without client authentication. It only serves the `Enrollment` service.
- For every call on 8443, the handler reads the verified certificate from `context.auth_context()["x509_pem_cert"]`, computes its SHA-256 fingerprint, takes the node id from the SAN URI, and checks that the fingerprint equals `nodes.cert_sha256` and that the node is neither `revoked` nor `quarantined`. Otherwise it aborts the call (`UNAUTHENTICATED` / `PERMISSION_DENIED`).
- The orchestrator's own server certificates for 8443/8444 are issued by our CA at startup (SAN = `ORCHESTRATOR_PUBLIC_HOST`) and renewed automatically. Nodes trust only our CA.

**Revocation is immediate.** The registry is checked on every call, and revoking a node also aborts its live `Session`. No CRL is needed.

### 13.5 The node container and stopping cleanly

Each laptop runs the agent in the `resume-extractor-node` image (`node/Dockerfile`, `node/docker-compose.yml`, README §8.4). Every agent flag also reads an environment variable (`ORCHESTRATOR_HOST`, `NODE_NAME`, `ENROLLMENT_TOKEN`, `ORCHESTRATOR_CA`, `OLLAMA_URL`, `MODEL`, `EMBED_MODEL`, `MAX_CONCURRENCY`, `TASK_TYPES`, `TLS_SERVER_NAME`, …).

- **First start:** the agent waits for Ollama, pulls missing models (`PULL_MODELS=true` in the image), enrolls with the one-time token and stores `node.key` + `node.crt` on the `/data` volume. The token is ignored once a certificate exists.
- **Server name:** the agent checks the orchestrator certificate against `ORCHESTRATOR_HOST`, or `TLS_SERVER_NAME` when the address differs from the certificate name (e.g. `host.docker.internal` in local benchmarks, a LAN IP).
- **Stopping (`docker stop`, SIGTERM):** the agent marks itself paused, cancels its running attempts and reports each one as `Fail{code: "released"}`, sends a final heartbeat with `free_slots = 0`, then closes the session. The orchestrator treats `released` as a hand-back: the attempt ends `cancelled`, the task goes straight back to `ready` without using up a fog attempt (`fog_attempts` is decremented), the node is not added to `excluded_nodes`, and nothing is recorded against its QoS. Assigns that arrive while stopping are answered with `released` too.
- **Reconnect ordering:** on a new `Session`, the old session's node entry is marked `suspect` first, and the new one is registered for scheduling only **after** reconciliation (§12.4). Otherwise an attempt assigned in between would be missing from the Hello's `in_flight` and wrongly failed as `lost_on_reconnect`.
- **Health:** the agent touches `/data/health` with each heartbeat; the image's `HEALTHCHECK` fails when it is older than 90 s.

## 14. Result acceptance and validation

### 14.1 Pipeline

Every result, from a node, the local executor or the internal executor, goes through `results.accept(attempt_id, output, usage, sig?)`. `RESULT_MAX_BYTES` defaults to 2 MiB, which comfortably fits the largest legal `ingest` output (1 500 lines × 300 characters):

| # | Step | On failure |
|---|---|---|
| 1 | The attempt exists, is `active`, and belongs to this node (node results) | Reject; protocol strike (§11.5) |
| 2 | Size ≤ `RESULT_MAX_BYTES` (2 MiB) | `invalid` (`too_large`) |
| 3 | Signature check (node results) | `invalid` (`bad_signature`) + quarantine |
| 4 | Restore redaction placeholders (§15) | — |
| 5 | Parse with `TaskSpec.output_model` | `invalid` (`schema`) |
| 6 | Run `TaskSpec.checks` (§14.2) | `invalid` (`check:<name>`), or *partial accept* for soft checks |
| 7 | **Acceptance transaction** (§14.3) | — |
| 8 | Update QoS stats; maybe schedule a spot check | — |

Steps 1–6 run outside any database lock. Only step 7 takes row locks.

### 14.2 Checks

Checks are registered per task type in `core/validate.py`. A check returns hard errors (reject) and soft issues (accept, with data dropped or flagged):

| Task type | Hard checks | Soft checks |
|---|---|---|
| `ingest` | Every line matches `^L\d+: ` and the numbers are contiguous from 1; `line_count` equals the number of lines; `line_count ≤ max_lines`; `page_count ≤ max_pages`; no line longer than `max_line_chars`; at least `MIN_TEXT_CHARS` (80) non-whitespace characters; `source_sha256` in the output equals the job's `source_sha256` (proves the node processed the right file); page line ranges are consistent with the numbering | `status = partial` → the page warnings are copied into the job's warnings |
| `segment` | Line ranges inside `[1, line_count]`; `start ≤ end`; no overlap within a matter; entries inside their section; matter in enum; coverage of non-blank lines ≥ `SEGMENT_MIN_COVERAGE` (0.9) | Uncovered lines → `other` section |
| `extract.*` | Every item's `source_lines` (if present) inside the slice | Dates parse as `YYYY[-MM]`, else nulled; `end ≥ start`, else both flagged |
| all with `skill_mentions` | — | **Evidence check:** a mention is kept only if `core.evidence.find_evidence(source, evidence)` finds its `evidence` **literally** in the task's source lines (line prefixes stripped). Whitespace and case may differ, words may not, and `+`/`#` are part of a word, so "C" never matches "C++". Failures are dropped and counted toward `evidence_pass` |
| `extract.*` | — | The same literal check applies to quoted fields (`responsibilities`, `achievements`, `highlights`): items not found in the slice are dropped and counted |
| `link_skills` | One decision per input mention key; every non-null `concept_uri` is one of that mention's supplied candidates | — |
| `summarize.*` | Length within bounds (`profile` ≤ 80 words, others ≤ 250) | Inferred skills below `INFERRED_SKILL_MIN_CONF` dropped |
| `embed` | Vector count = item count; dimension = `EMBED_DIM`; all values finite | — |

### 14.3 Acceptance transaction

```sql
BEGIN;
SELECT … FROM task_attempts WHERE id = $a FOR UPDATE;          -- must still be 'active'
SELECT … FROM tasks WHERE id = $t FOR UPDATE;
-- if task already succeeded/cancelled/dead:
--     UPDATE task_attempts SET outcome='superseded', … ; COMMIT; return
UPDATE task_attempts SET outcome='succeeded', finished_at=now(), duration_ms=…, input_tokens=…,
                         output_tokens=…, model=…, result_sha256=…, node_signature=… WHERE id=$a;
UPDATE task_payloads SET output=$output, output_attempt_id=$a WHERE task_id=$t;
UPDATE tasks SET status='succeeded', finished_at=now() WHERE id=$t AND status IN ('leased','running');
UPDATE task_attempts SET outcome='superseded', finished_at=now()
       WHERE task_id=$t AND outcome='active' AND id <> $a RETURNING id, node_id;   -- send cancel after commit
SELECT pg_notify('re_task_done', $job_id);
COMMIT;
```

For **spot-check** attempts, only the attempt row is updated: no payload or task change, no notify.

**`ingest` is stored differently.** Its output contains the whole CV text, so in the same transaction:

- `numbered_text` is removed from the output and written, Fernet-encrypted, to `job_documents` (with `source_attempt = $a`),
- `task_payloads.output` keeps only the metadata (`format`, `line_count`, `page_count`, `pages`, `status`, `ocr_used`, `warnings`, `extractor`),
- the regex part of the redaction map is built from the text and written to `job_secrets` (§15).

Plain CV text is therefore never stored in `task_payloads`.

## 15. Redaction

- **Map building.** When the `ingest` result is accepted (§14.3), the orchestrator scans the returned text (not the file) for emails, phone numbers (E.164 and common local formats), URLs and street-address patterns. After `segment`, it adds the candidate's full name, first name and last name from `DocumentMetadata`. Each distinct value gets a stable placeholder: `<EMAIL_1>`, `<PHONE_1>`, `<URL_1>`, `<ADDR_1>`, `<NAME>`, `<FIRST_NAME>`, `<LAST_NAME>`. The map is stored Fernet-encrypted in `job_secrets`.
- **At dispatch.** If the target is a node with `trust_tier != 'trusted'`, the gateway applies the map to every string in the task input. Trusted nodes, the local executor and the internal executor get the original input.
- **On result.** Placeholders in the output are replaced with the real values before validation (§14.1 step 4), so stored outputs never contain placeholders.
- **Pre-condition.** `extract.*` and later tasks can only go to non-trusted nodes once the map is final (after `segment`). `ingest` and `segment` are `pii: true` (trusted nodes or local only). A file can't be redacted before it's been read, and `segment` needs the whole text to find the name.
- **Cloud LLM.** The local executor sends unredacted text to the configured cloud LLM. That's the premise of single mode. `CLOUD_LLM_REDACT=true` applies the same redaction to local-executor inputs, for deployments where the cloud provider must not see PII.

## 16. Ingest and text extraction

The split is strict: **the orchestrator stores the file, and a node turns it into text.** The orchestrator never opens, renders or parses a document. Its only looks at the content are the magic-byte check, the DOCX container listing and the antivirus scan, which runs in a separate `clamd` container (§16.1a).

**No file reaches a laptop before it has passed both malware layers that can run centrally.** Files sit in `quarantine` until the scan is clean, and the node source endpoint (§12.5) only ever serves from `clean`.

**Submitting a CV doesn't require the orchestrator to be up.** The pyfac site submits through a durable inbox, an Azure Storage Queue (§16.0). If the orchestrator, or the whole VM, is down, CVs wait in the queue and are processed when it comes back.

```
site ─▶ size + type check ─▶ Blob [quarantine] ─▶ Queue message ─────┐   (orchestrator may be down)
                                                                     ▼
orchestrator inbox drain ─▶ [job created] ─▶ scan task: DOCX policy + clamd ─▶ Blob [clean] ─▶ ingest on a node
                                                                                              (PDF active-content policy,
                                                                                               then parse + OCR)
```

### 16.0 Submission inbox (Azure Storage Queue)

**Decision (2026-10-11):** submissions go through an **Azure Storage Queue**, not through a synchronous call to the orchestrator and not through a serverless database. Reasons:

- a queue is a durable buffer for a consumer that may be offline;
- there's no compute to keep awake;
- it costs fractions of a cent per 10 000 operations.

A serverless Postgres such as the site's Neon database was rejected as the inbox. Polling would keep it awake all month, its pooled connections don't support `LISTEN/NOTIFY`, and scaling to zero ends sessions.

**Azure resources** (one storage account, created by `infra/setup-storage.*`):

| Resource | Purpose |
|---|---|
| Blob container `quarantine` | Uploaded, not yet scanned. No lifecycle rule: a file stays until the orchestrator acts on it (moved to `clean`, rejected, or erased), because its queued message never expires. |
| Blob container `clean` | Scanned and accepted. Laptops get files only from here, via the orchestrator (§12.5). |
| Queue `resume-submissions` | The inbox. Message TTL `-1` (never expires); an age alert covers forgotten messages. |
| Queue `resume-submissions-poison` | Messages that can never be processed (unreadable, or breaking the submission rules), kept for inspection; no TTL. A valid submission is never moved here: if handling it fails (Postgres or storage down, a bug) it stays queued and is retried, logged as an error after `INBOX_ALERT_DEQUEUE` (5) attempts. |

**Message** (JSON, UTF-8, < 1 KB, no CV content and no file name, because names often contain the candidate's name):

```jsonc
{
  "v": 1,
  "type": "submit",                       // "submit" | "erase"
  "job_id": "0b6c…",                      // uuid generated by the submitter; the idempotency key
  "source": "pyfac-site",
  "client_ref": "user_123",               // the site's user id, opaque to the orchestrator
  "blob_key": "quarantine/0b6c….pdf",
  "content_type": "application/pdf",
  "size_bytes": 412331,
  "sha256": "9c1d…",
  "priority": 5,
  "submitted_at": "2026-10-11T18:20:00Z"
}
```

`erase` messages carry only `v`, `type`, `job_id` and `source`. They ask the orchestrator to cancel the job if it's active and delete everything it holds for it (blobs, rows, embeddings), as in `DELETE /v1/jobs/{id}`. The `job_id` is also recorded in `erased_jobs`, because an `erase` can be handled before its `submit` (the student replaced or deleted a CV still waiting in the queue). A `submit` whose `job_id` is there is dropped with its file, and a redelivered `submit` can't re-create an erased job.

A `submit` whose file is missing from quarantine should not happen: the site writes the file before the message and nothing deletes it on a timer. If it happens anyway (deleted by hand, a storage incident), the job becomes `failed` with `upload_missing` and the site is told, rather than the submission vanishing with the student's status stuck on "processing".

**Submitter side** (the pyfac site's upload route, spec'd here because the orchestrator depends on it):

1. Enforce 8 MB (Content-Length plus a streaming byte count) and check the magic bytes (`%PDF-`, or a ZIP containing `word/document.xml`), as in `core/text/file_type.py`.
2. Generate `job_id`. Stream the file to `quarantine/<job_id>.<ext>`, computing SHA-256 on the way.
3. Enqueue the `submit` message (JSON, base64-encoded as the queue message text, `messagettl=-1`). **Order matters:** the blob first, then the message, so a message never points to a missing file. If enqueueing fails, return `503`. The orphan blob stays in quarantine (the site has no delete permission, and nothing deletes on a timer); it is the one file there that no message accounts for.
4. Record the submission in the site's own database (status `queued`) and respond.

Credentials: the storage account keeps **shared-key access disabled**, so the site authenticates as its own **Entra ID app** (client credentials, bearer token on the Blob/Queue REST APIs). It holds only a custom write-only role on the `quarantine` container and **Storage Queue Data Message Sender** on `resume-submissions` (`infra/setup-storage.*`, `SITE_PRINCIPAL_ID`). Even a leaked site credential can't read CVs, list, delete or consume the queue. Local development can use SAS URLs (e.g. Azurite) instead. Implementation: `pyfac/lib/resumes/azure-storage.ts`, `pyfac/app/api/resumes/me/route.ts`.

**Orchestrator side, the inbox drain** (leader-only loop, `orchestrator/ingest/inbox.py`):

- At startup, then every `INBOX_POLL_S` (2 s), it receives up to 32 messages with a visibility timeout of `INBOX_VISIBILITY_S` (60 s).
- For each `submit` message:
  - validate it (schema, `blob_key` under `quarantine/`, size ≤ `MAX_FILE_BYTES`);
  - `INSERT` the job (`queued`, `blob_key`, `source`, `client_ref`, `sha256`) and its `scan` task with `ON CONFLICT (id) DO NOTHING`;
  - `NOTIFY re_tasks`;
  - **then** delete the message;
  - send a `processing` status webhook to the submitter (§17.2).
- Queues deliver **at least once**, so the same message can arrive twice. The job id makes the insert idempotent, so a duplicate is simply deleted.
- A message that can never be processed (unreadable, or breaking the submission rules) is moved to the poison queue and logged. A `blob_key` whose blob doesn't exist fails the job with `upload_missing` (§16.0).
- **The queue is the source of truth: a valid submission is never dropped or poisoned for failing.** If handling it fails (Postgres or storage down, a bug), it stays queued and comes back after the visibility timeout, however many times that takes. From `INBOX_ALERT_DEQUEUE` attempts on, each failure is logged as an error.
- **Backlog after downtime:** the drain doesn't throttle itself. The scheduler's priority and aging (§10.2) spread the work fairly. Metrics expose the queue length and the age of the oldest message.

`REUSE_RESULTS`: if a completed job with the same `(sha256, pipeline_version)` exists, the new job is created as a **clone** (profile copied, status `completed`, quarantine blob deleted, no tasks).

### 16.1 Direct upload (public API `POST /v1/jobs`, single mode)

Other API clients, and single mode without Azure (`INBOX_BACKEND=none`), upload straight to the orchestrator. That path requires the orchestrator to be up:

1. Read the multipart stream in 64 KiB chunks straight into `quarantine/<job_id>.<ext>`, counting bytes and computing SHA-256. Once the count passes `MAX_FILE_BYTES` (8 MiB): abort, delete the blob, return `413`.
2. `core.text.file_type.detect_file_type` on the bytes. If it's `None`: delete, return `400 unsupported_file_type`.
3. `REUSE_RESULTS` clone, as above.
4. One transaction: insert the job (`queued`) and its `scan` task, then `NOTIFY re_tasks`. Return `202`.

If anything fails before step 4 commits, the quarantine blob is deleted in a `finally` block.

From the `scan` task onwards, both paths are identical.

### 16.1a Malware scan (stage 0, internal task `scan`)

The scan runs as the job's first task on the internal executor, so it gets the normal retry handling. It does two things, in order:

1. **DOCX policy:** `core.text.active_content.docx_findings`, a ZIP listing plus the small `.rels` files, never document content. Any finding → delete the blob, job `failed` with `active_content` (macros, ActiveX, embedded OLE objects, templates or OLE links pointing to the **network**, i.e. remote template injection; a local `file:///` template path, which Word records routinely, is allowed) or `corrupt_document` (zip bomb, broken container).
2. **Antivirus:** the executor streams the quarantine blob to **ClamAV's `clamd`** with the `INSTREAM` command over TCP (`zINSTREAM\0`, then chunks prefixed with a 4-byte big-endian length, then a zero-length chunk). It then reads the reply: `stream: OK` or `stream: <signature> FOUND`. The client is about 30 lines with no dependency (`orchestrator/ingest/clamav.py`).

| Result | Action |
|---|---|
| `OK` | Copy to `clean/<job_id>.<ext>`, delete the quarantine blob, set `jobs.blob_key`, task `succeeded`. The engine creates `ingest` (input as in §12.5). |
| `FOUND` | Delete the quarantine blob. The job is `failed` with `malware_detected`, and `error_detail` holds the signature name (never file content). Audit log entry and metric. |
| `clamd` unreachable, timeout, `ERROR` or size-limit reply | Retry with backoff (internal executor: 3 attempts over about a minute). Then the job is `failed` with `scan_unavailable`. **Fail closed:** an unscanned file is never released. |

`clamd` deployment:

- `clamav/clamav` container on the orchestrator's internal Docker network only. No published port, no internet access except for `freshclam` signature updates.
- `clamd.conf`: `StreamMaxLength 10M` (above `MAX_FILE_BYTES`), `MaxScanSize 100M`, `MaxFileSize 25M`, `MaxRecursion 10`, `AlertExceedsMax yes` (an archive too deep or large to scan is treated as a finding, not as clean), `AlertOLE2Macros yes`, `AlertEncrypted yes`, `ScanPDF yes`, `ScanOLE2 yes`, `ScanArchive yes`, `PhishingSignatures no`.
- `freshclam` updates signatures several times a day. `/readyz` reports `degraded` and a metric alerts when signatures are older than `SCAN_SIGNATURE_MAX_AGE_H` (48 h). Scanning continues, because stale signatures are better than none, but someone needs to look.
- In single mode, the same sidecar runs next to the single server. `SCAN_MODE=off` exists for local development only, and the orchestrator refuses it when `MODE=fog`.

**What the scan does and doesn't do:** ClamAV recognises *known* malware and some suspicious structures. It won't catch a new exploit aimed at the PDF parser. The other layers cover that: the active-content policy (DOCX in the scan task, PDF on the node before any page is read or OCRed, `core/text/active_content.py`), and parsing inside the hardened, disposable node container (§16.2).

### 16.1b After the scan

Page count, encryption and "does it contain any text" are **not** checked here. Those need the file to be parsed, so they're reported by the `ingest` node as document errors (§16.3). For callers, `too_many_pages`, `encrypted_document` and similar arrive as a **job failure code** (`GET /v1/jobs/{id}`, webhook, site status `failed`), not as a synchronous `400`.

### 16.2 The `ingest` task (runs on a node)

`ingest` is the first dispatched task of every job: **file → numbered text, then the LLM split** (§6.2). It's implemented in `core/handlers/ingest.py` and specified fully in spec 03. Here is the contract the orchestrator relies on for the file → text part:

- **Where it runs:** a `trusted` node whose capabilities include `ingest` and a `documents` block, e.g. `{"formats": ["application/pdf", "…wordprocessingml.document"], "max_bytes": 8388608, "ocr_languages": ["eng", "fra"], "tesseract": "5.4.1", "pymupdf": "1.24.10"}`. There is **no** fallback to the orchestrator in fog mode by default (§9.3, `LOCAL_FALLBACK_TYPES`). Single mode runs it in the local executor by design.
- **Input:** the source reference, limits and OCR languages (§12.5). The node downloads the file and verifies its SHA-256 before parsing.
- **Processing:** this is implemented and tested in `core/text/extract.py` (`extract_document`), ported from talent-matcher phase 1, which was checked against 255 distinct real CVs:
  - PDF: positioned words per page, put into **reading order** by recursive whitespace-gutter cuts (`core/text/layout.py`), so two- and three-column CVs and full-width headings read correctly. This is a geometric heuristic for left-to-right layouts.
  - OCR (`ocr_mode=auto`): a page is OCRed (Tesseract TSV, 300 dpi, 60 s and 40 MP limits) when it has no words, has an image covering ≥ 20 % of the page, or when the positioned words miss native text tokens. OCR words that the native layer lacks are **merged** by coordinates (`native+ocr`), with icon noise filtered; native text is never replaced by a weaker OCR result.
  - Verified blank pages (no images, drawings or annotations, and a white render) are skipped without blocking the document.
  - DOCX: paragraphs, plus table rows joined with ` | `, in document order. There's no page count, and embedded images are not OCRed.
  - Non-empty lines are numbered `L{n:03d}: …`, and lines over `max_line_chars` are wrapped.
  - A page that still can't be read makes the result `status: "partial"`. The job continues, and the page warnings are carried into the profile's warnings.
  - Tesseract missing on the executor raises `OcrUnavailable`. The node reports `fail` `ocr_unavailable`, which is an executor error, so the task moves to another node and the node's `F` and `Q` suffer.
- **Output:** `{text, split, split_error}`, where `split` is the `SegmentOutput` of §6.2 (or null with `split_error`) and `text` is an `ExtractTextOutput` (`core/schemas/text.py`): `source_sha256` (must match the job), `format`, `numbered_text`, `line_count`, `page_count` (null for DOCX), `pages[]` (each with its line range, `extraction_method` ∈ native/ocr/native+ocr/blank/docx, `ocr_confidence`, `needs_ocr`, warnings), `status`, `ocr_used`, `warnings`, `extractor` versions. It's validated by the `ingest` checks (§14.2) and stored as described in §14.3.
- **Sandbox on the node:** parsing runs in a child process with a timeout and memory limit, in the hardened container (README §8.3). An exploit hidden in a PDF lands on a disposable node with no inbound ports and no credentials beyond its own certificate. It never reaches the orchestrator.

### 16.3 Document errors

Some failures are caused by the **file**, not the node: `corrupt_document`, `encrypted_document`, `active_content` (PDF JavaScript, launch actions, RichMedia, XFA, or attached files other than plain data `.xml/.json/.txt/.csv`; found before any page is read), `too_many_pages`, `document_too_long`, `empty_document`. A node reports them with `fail` (§12.3). Retrying such a file on more nodes would waste capacity, but a buggy node shouldn't be able to fail a job alone either. The rule (`handle_document_error` in §9.4):

1. **First report:** the task is requeued once on a **different** executor (another trusted node, or local if allowed) with `confirm_error = <code>` in its requirements. It doesn't count toward `MAX_ATTEMPTS`, and no QoS penalty is applied yet.
2. **Confirmed** (the second executor reports the same code): the task is `dead`, the job is `failed` with that code, and neither node is penalised.
3. **Contradicted** (the second executor succeeds): the result is accepted, and the first node's attempt is recorded as `invalid` (`false_document_error`), which counts against its `Q`.
4. **No other executor** within `NO_NODE_FALLBACK_S`: the reported code is accepted as is and the job fails with it.

## 17. Public, site and admin APIs

Errors use `application/problem+json`:

```json
{ "type": "https://errors.resume-extractor/unsupported_file_type", "title": "Unsupported file type",
  "status": 400, "code": "unsupported_file_type", "detail": "Only PDF and DOCX files are accepted." }
```

### 17.1 Public API (`:8080/v1`)

Auth: `Authorization: Bearer <api_key>`. The key is looked up by `sha256`, scopes are checked, and revoked keys get `401`.

| Endpoint | Scope | Request | Response |
|---|---|---|---|
| `POST /v1/jobs` | `jobs:write` | multipart: `file` (required); `priority` 0–9; `region`; `profile` (`staged`/`one_shot`); `callback_url`. Header `Idempotency-Key` (optional, ≤ 64 chars) | `202 {job_id, status, links: {self, result}}`. A repeated idempotency key returns the original job with `200`. |
| `GET /v1/jobs/{id}` | `jobs:read` | — | `200 {id, status, stage, profile, priority, created_at, started_at, completed_at, error: {code, detail}?, progress: {<stage>: {total, succeeded, running, dead}}}` |
| `GET /v1/jobs/{id}/result` | `jobs:read` | `?include=provenance` | `200 CandidateProfile` · `409` if not completed · `404` |
| `DELETE /v1/jobs/{id}` | `jobs:write` | — | `204`. Cancels the job if active, then erases it: blob, job rows (cascade), embeddings. |
| `GET /v1/jobs` | `jobs:read` | `?status=&limit=&cursor=` | Paginated list, newest first |
| `GET /v1/jobs/{id}/export/talentmatch` | `jobs:read` | — | `200 {phase1, phase2}` in TalentMatch's Phase 1 document and Phase 2 profile schemas (README §13, "Hand-off to TalentMatch"). `full_text` is the numbered text with the line prefixes stripped, and all evidence offsets refer to it. Before responding, every quote is re-checked with `core.evidence.find_evidence` against `full_text`. |

Clients only see their own jobs: a job of another client returns `404`.

Job `error.code` values. **Reported as `failed`** (the document's fault, or its file lost): `not_a_resume`, `malware_detected`, `active_content`, `encrypted_document`, `corrupt_document`, `empty_document`, `too_many_pages`, `document_too_long`, `upload_missing` (a queued submission whose file is not in quarantine). **Ours, never reported** (the job is retried, then `stalled`; the code is kept on the job for whoever investigates): `scan_unavailable`, `text_extraction_failed`, `extraction_failed`, `embedding_failed`, `deadline_exceeded`, `internal_error`.

**Webhooks:** when a job reaches a terminal status and has a `callback_url` (https, host in `api_clients.callback_hosts`), the orchestrator `POST`s `{job_id, status, error_code?}` with header `X-Signature: t=<unix>,v1=<hex hmac_sha256(secret, t + "." + body)>`. Retries: 5 times with exponential backoff (10 s → 30 min). Redirects are not followed.

### 17.2 pyfac site integration (queue in, webhooks out)

The site no longer calls the orchestrator to upload. It owns `/api/resumes/me` and the per-user CV record **in its own database**: one row per user, the current `job_id`, file name, size, status, and the in-flight upload lock that gives `409`. It submits through the queue (§16.0). The orchestrator therefore keeps no `user_resumes` table and never sees file names.

- **Replace:** the site enqueues `submit` for the new `job_id`, then `erase` for the old one.
- **Delete:** the site enqueues `erase` and deletes its own row.
- **Status:** on every job status change, the orchestrator sends a signed webhook to `SITE_CALLBACK_URL`, using the generic webhook mechanism of §17.1 (signature `X-Signature`, retries, `webhook_outbox`):

  ```json
  { "job_id": "0b6c…", "client_ref": "user_123", "status": "processing", "error_code": null, "at": "2026-10-11T18:21:03Z" }
  ```

  A `ready` event also carries `prefill`: what the site needs to prefill the student's profile card, from the finished profile and nothing else: `first_name`, `last_name` (the header extraction's, checked literally), `email`, `phone`, `linkedin_url`, `github_url`, `academic_status` (`engineering_cycle | licence | master | doctorate | graduate | other`, from the education entries: the degree still being studied, or `graduate`) and `institution`. Empty fields are left out.

  `status` maps to what the site's `/dashboard` displays (`pyfac/components/site/ResumePortal.tsx`; a `processing` event moves it from Received to In review): `queued`/`running` → `processing`, `completed` → `ready`, `failed` → `failed`. Events: picked up from the inbox (`processing`), completed (`ready`), failed (`failed` + `error_code`). The site ignores events for a `job_id` that is no longer the user's current one.
- **While the orchestrator is down,** the site shows its own `queued`/`processing` state. Nothing is lost: messages wait in the queue, and webhooks wait in the outbox. The site measures how long each step has taken (on the server's clock) and says "taking longer than usual" after 10 minutes waiting or 30 minutes in review, reassuring the student that the file is safe. It only asks for a new upload when the job has actually failed, and it keeps checking, so a late result still lands.

### 17.3 Admin API (`:8082/admin`)

Auth: `Authorization: Bearer <admin_api_key>` with scope `admin`. Every mutating call writes the admin identity into `node_events.actor`.

| Endpoint | Purpose |
|---|---|
| `POST /admin/enrollment-tokens` `{display_name, region, trust_tier, owner?, ttl_s ≤ 86400}` | Returns the token **once**. |
| `GET /admin/nodes` | Nodes with status, tier, live connection, free slots, last seen. |
| `GET /admin/nodes/{id}` | Full row, capabilities, current stats per type, score breakdown for a sample task of each class. |
| `POST /admin/nodes/{id}/promote` `{tier}` | Change the tier (`standard` → `trusted` etc.). |
| `POST /admin/nodes/{id}/quarantine` / `reinstate` / `revoke` | Lifecycle actions. |
| `POST /admin/nodes/{id}/drain` | Stop sending new work to the node. |
| `GET /admin/decisions?limit=` | Recent scheduling decisions with factor breakdowns. |
| `GET` / `PUT /admin/qos/weights` | Read or replace the weights (validated, hot-reloaded). |
| `POST /admin/api-clients` / `DELETE /admin/api-clients/{id}` | Manage API keys. |
| `GET /admin/jobs/{id}/tasks` | Tasks and attempts of a job (no payloads), for debugging. |

## 18. Background loops

All run only on the leader.

| Loop | Period | Does |
|---|---|---|
| Scheduler | event + 500 ms | §10.1 |
| Engine sweep | 2 s | `advance()` on completed stages; job deadlines |
| Ack / lease / exec-deadline expiry | 1 s | §10.4: expires attempts, applies the retry rule |
| Heartbeat monitor | `HEARTBEAT_INTERVAL_S` | Node `suspect` / `offline` transitions (§7.4) |
| Hedging | 1 s | §10.5 |
| Stats flush | 5 s | Persists dirty `node_stats` |
| Availability roll-up | 60 s | Updates the current hour's `node_availability` bucket |
| Cert renewal nudge | 60 s | Sends `renew` to nodes past ⅔ of their certificate TTL |
| **Inbox drain** | startup + `INBOX_POLL_S` (2 s) | §16.0: queue → jobs, poison handling |
| Webhook sender | event + 5 s | Delivers and retries webhooks (outbox table `webhook_outbox`), including the site status callbacks (§17.2) |
| Retention purge | hourly | Deletes clean blobs, `task_payloads` (the relink jobs' too) and `job_documents` of jobs finished more than `RAW_RETENTION_DAYS` ago and stamps `jobs.raw_purged_at`; unused expired enrollment tokens; delivered webhooks older than 30 days. `profiles.link_state` keeps what relinking needs (segment date ranges, reference date, query contexts) |
| Relink scheduler | `RELINK_POLL_S` (60 s) | §6.6: completed profiles on an older ontology revision get a relink job, oldest first, at most `RELINK_MAX_ACTIVE` (4) at a time, only once the new revision is indexed; a profile whose relink failed waits a day |
| Hedging | 1 s | §10.5 |

The webhook outbox, which the DDL above doesn't show:

```sql
CREATE TABLE webhook_outbox (
  id bigserial PRIMARY KEY, job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  url text NOT NULL, body jsonb NOT NULL, attempts int NOT NULL DEFAULT 0,
  next_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz, last_error text
);
```

## 19. Configuration

Loaded with `pydantic-settings` from the environment (prefix-less), with an optional `.env` file. Invalid configuration → refuse to start, listing every error.

| Variable | Type / default | Mode | Meaning |
|---|---|---|---|
| `MODE` | `single` \| `fog` = `single` | — | Deployment mode |
| `ROLES` | csv = `api,leader,admin` | — | §3.1 |
| `DATABASE_URL` | str, required | — | `postgresql+asyncpg://…` |
| `DB_POOL_SIZE` | int = 10 | — | |
| `AUTO_MIGRATE` | bool = true | — | |
| `BLOB_BACKEND` | `local` \| `s3` \| `azure` = `local` | — | |
| `BLOB_URI` | str = `./data/blobs` | — | Path, `s3://bucket/prefix`, or Azure account URL |
| `DATA_ENCRYPTION_KEY` | Fernet key, required | — | Encrypts `job_documents`, `job_secrets`, webhook secrets. `MultiFernet` with comma-separated keys allows rotation. |
| `PIPELINE_VERSION` | str, required | — | E.g. `2026.10.0` |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | str | single; fog fallback | Cloud LLM (OpenAI-compatible) |
| `LLM_TIMEOUT_S` | int = 120 | | |
| `EMBED_BACKEND` | `remote` \| `local` = `remote` | | |
| `EMBED_BASE_URL` / `EMBED_API_KEY` / `EMBED_MODEL` / `EMBED_DIM` | | | Pinned embedding model |
| `CLOUD_LLM_REDACT` | bool = false | | §15 |
| `INTERNAL_CONCURRENCY` | int = 2 | | |
| `CPU_POOL_SIZE` | int = 2 | | Process pool the **local executor** uses for `ingest` |
| `EXTRACT_TIMEOUT_S` | int = 120 | | Per-file parsing limit (local executor; sent to nodes as part of `exec_deadline`) |
| `OCR_LANGUAGES` | csv = `eng,fra` | | Sent in `ingest` requirements and input. `ara` is installable, but the reading-order algorithm is left-to-right only, so Arabic CVs aren't supported yet |
| `GATE_MIN_CONF` | float = 0.80 | | Resume gate threshold (§6) |
| `LINK_TOP_K` / `LINK_MIN_CONF` | 5 / 0.90 | | Skill linking (§6.5) |
| `INGEST_SPLIT_RETRIES` | int = 2 | | Local split retries on the ingest node (§6.2) |
| `AFFINITY_BONUS` | float = 0.10 | fog | Score bonus for the node that ran the previous step of a segment (§6.3) |
| `LINK_VALIDATOR_VERSION` | str = `equivalence-v4` | | Part of the `link_decisions` cache key; bump it when the prompt changes |
| `SOURCE_MAX_FETCHES` | int = 3 | fog | §12.5 |
| `MIN_TEXT_CHARS` | int = 80 | | `ingest` check (§14.2) |
| `LOCAL_CONCURRENCY` | int = 4 | | |
| `LOCAL_MAX_ATTEMPTS` | int = 3 (single) / 2 (fog) | | |
| `LOCAL_ALLOWED_IN_FOG` | bool = true | fog | |
| `LOCAL_FALLBACK_TYPES` | csv globs = `segment,one_shot,extract.*,link_skills,summarize.*,embed` | fog | Task types allowed to fall back to the local executor (§9.3). `ingest` is deliberately absent, so the orchestrator never parses files or runs OCR in fog mode. |
| `MAX_ATTEMPTS` | int = 3 | fog | Fog attempts before local fallback |
| `NO_NODE_FALLBACK_S` | int = 30 | fog | |
| `MIN_SCORE` / `WAIT_FOR_BETTER_S` | 0.35 / 10 | fog | §10.3 |
| `SCORING` | `greedy` \| `softmax` = `greedy` | fog | |
| `QOS_WEIGHTS_FILE` | path = `config/qos_weights.yaml` | fog | |
| `HALF_LIFE_S` | int = 86400 | fog | Decay of reliability counts |
| `MAX_SHARE` | float = 0.5 | fog | |
| `HEDGE_TYPES` | csv = `ingest,segment,one_shot` | fog | |
| `SPOT_CHECK_RATE_STANDARD` / `_PROBATION` | 0.05 / 1.0 | fog | |
| `PROBATION_TASKS` | int = 50 | fog | |
| `AGREEMENT_MIN` | float = 0.6 | fog | |
| `HEARTBEAT_INTERVAL_S` | int = 10 | fog | |
| `NODE_MIN_BATTERY` | int = 30 | fog | % below which a laptop that isn't charging gets no new tasks |
| `ACK_TIMEOUT_S` | int = 5 | fog | |
| `EXEC_MIN_S` / `EXEC_FACTOR` | 300 / 3.0 | fog | |
| `HEDGE_TYPES` / `HEDGE_MIN_S` | `ingest,segment,one_shot` / 60 | fog | |
| `RELINK_MAX_ACTIVE` / `RELINK_POLL_S` | 4 / 60 | both | 0 turns relinking off |
| `RETENTION_POLL_S` | 3600 | both | |
| `RECOVERY_GRACE_S` | int = 60 | fog | |
| `NODE_CERT_TTL_H` | int = 24 | fog | |
| `CA_CERT_PATH` / `CA_KEY_PATH` / `SIGNING_KEY_PATH` | paths | fog | Docker secrets |
| `ORCHESTRATOR_PUBLIC_HOST` | str | fog | Host name in the gRPC server certificates; what laptops connect to |
| `GRPC_PORT` / `GRPC_ENROLL_PORT` | 8443 / 8444 | fog | §12.1 |
| `AGENT_VERSIONS_ALLOWED` | csv semver ranges = `>=1.0,<2` | fog | |
| `MAX_FILE_BYTES` | int = 8388608 | | |
| `MAX_PAGES` / `MAX_LINES` | 15 / 1500 | | Sent to the `ingest` node as limits, and enforced again by the checks |
| `SCAN_MODE` | `clamd` \| `off` = `clamd` | | `off` is for local development only; refused when `MODE=fog` |
| `CLAMD_HOST` / `CLAMD_PORT` | `clamav` / `3310` | | Sidecar address, internal network only |
| `SCAN_TIMEOUT_S` | int = 60 | | Per-file scan timeout |
| `SCAN_SIGNATURE_MAX_AGE_H` | int = 48 | | Older signatures → `/readyz` degraded + alert |
| `REJECT_ACTIVE_CONTENT` | bool = true | | DOCX policy at upload, PDF policy on the node (sent in the `ingest` input) |
| `JOB_DEADLINE_S` | int = 3600 | | |
| `REUSE_RESULTS` | bool = false | | §16.1 step 4 |
| `SEGMENT_MIN_COVERAGE` | float = 0.9 | | |
| `BATCH_MAX_LINES` / `BATCH_MAX_PARTS` | 12 / 4 | | |
| `INFERRED_SKILL_MIN_CONF` | float = 0.6 | | |
| `RAW_RETENTION_DAYS` | int = 30 | | |
| `INBOX_BACKEND` | `azure_queue` \| `none` = `azure_queue` | | `none`: only direct `POST /v1/jobs` (single mode without Azure) |
| `AZURE_STORAGE_ACCOUNT_URL` | str | | Blob + Queue account (the orchestrator uses a managed identity or a connection string; the site uses SAS) |
| `INBOX_QUEUE` / `INBOX_POISON_QUEUE` | `resume-submissions` / `resume-submissions-poison` | | |
| `INBOX_POLL_S` / `INBOX_VISIBILITY_S` / `INBOX_ALERT_DEQUEUE` | 2 / 60 / 5 | | §16.0 |
| `INBOX_MAX_AGE_ALERT_H` | int = 24 | | Alert when the oldest message is older than this |
| `SITE_CALLBACK_URL` / `SITE_CALLBACK_SECRET` | str | | Status webhooks to the pyfac site (§17.2) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | str, optional | | Tracing off if unset |
| `LOG_LEVEL` | str = `info` | | |

## 20. Observability

**Logs** are JSON, one event per line, with `ts`, `level`, `event`, and any of `job_id`, `task_id`, `attempt_id`, `node_id`, `stage`, `type` that apply. **CV content, redaction maps, API keys and tokens are never logged.** A `structlog` processor drops any key in a deny-list (`input`, `output`, `text`, `evidence`, `email`, …) as a safety net.

**Metrics** (all prefixed `re_`):

| Metric | Type | Labels |
|---|---|---|
| `re_jobs_total` | counter | `status`, `profile` |
| `re_job_duration_seconds` | histogram | `profile` |
| `re_stage_duration_seconds` | histogram | `stage` |
| `re_task_attempts_total` | counter | `type`, `executor`, `purpose`, `outcome` |
| `re_task_wait_seconds` | histogram | `type` (ready → assigned) |
| `re_tasks_ready` | gauge | `kind` |
| `re_nodes` | gauge | `status`, `tier` |
| `re_node_free_slots` | gauge | `node` |
| `re_node_score_factor` | gauge | `node`, `class`, `factor` |
| `re_fallback_total` | counter | `type`, `reason` (`exhausted`, `no_node`, `pii`) |
| `re_hedges_total` | counter | `type`, `won` |
| `re_validation_failures_total` | counter | `type`, `check` |
| `re_inbox_messages_total` | counter | `type`, `result` (`created`, `duplicate`, `poison`) |
| `re_inbox_backlog` / `re_inbox_oldest_age_seconds` | gauge | — |
| `re_scans_total` | counter | `result` (`clean`, `found`, `error`) |
| `re_scan_signature_age_hours` | gauge | — |
| `re_active_content_rejections_total` | counter | `format`, `finding` |
| `re_llm_tokens_total` | counter | `direction`, `executor`, `model` |
| `re_node_sessions` | gauge | — |

**Traces:** a root span per job (`job`), a child span per stage, and per attempt (`attempt`, with executor and node attributes). `traceparent` is included in `assign` bodies so nodes can continue the trace.

**Health:** `/healthz` reports that the process is alive. `/readyz` checks the DB connection, blob store reachability and the migration version, and reports `leader: bool`.

## 21. Security summary

| Threat | Mitigation |
|---|---|
| Forged or tampered submissions | The site's Entra app can only create blobs in `quarantine` and send messages to the queue (no read, no list, no delete, no dequeue). The orchestrator validates every message and moves bad ones to the poison queue. The file is then type-checked, policy-checked and scanned anyway (§16). |
| Forged status updates to the site | Status webhooks are HMAC-signed with `SITE_CALLBACK_SECRET`, and the site ignores unknown or stale `job_id`s |
| Stolen API key | Hashed at rest, scoped, revocable; clients only see their own jobs |
| Rogue machine pretends to be a node | Single-use enrollment tokens, CA-issued certs, mTLS, fingerprint check on every request |
| Stolen node certificate | 24 h lifetime, immediate revocation via the registry check |
| Malicious node returns fabricated data | Schema and semantic checks, evidence check, spot checks with an agreement score, quarantine, result signatures for attribution |
| Malicious node harvests PII | Trust tiers, redaction before dispatch, `pii` tasks trusted-only |
| Forged task sent to a node | Orchestrator-signed `assign` messages |
| Malicious upload (malware, macros, zip bomb, exploit PDF) | Three layers before a laptop parses anything: (1) ClamAV scan in an isolated sidecar, failing closed, with files held in quarantine until clean (§16.1a); (2) active-content policy, DOCX at upload and PDF on the node before any page is read or OCRed; (3) the orchestrator never parses files: it only checks magic bytes, enforces the size limit while streaming, and lists DOCX containers. Parsing happens on a hardened, disposable node in a child process with time and memory limits (§16.2). The node must verify the file's SHA-256 before it parses anything. |
| Node downloads files it shouldn't | The source endpoint only serves the file of an active `ingest` attempt held by the caller, with a fetch limit, and only to trusted nodes (§12.5) |
| SSRF via `callback_url` | https only, per-client host allowlist, no redirects |
| PII at rest | `job_documents` and `job_secrets` app-encrypted; raw data purged after retention; full erasure via the API |
| PII in logs | Deny-list processor; content never logged |

## 22. Testing strategy

| Level | What | How |
|---|---|---|
| Unit | QoS factors and score; lifecycle rules; priority formula; retry rule; token estimates; redaction round-trip; stage policies; task id determinism | Pure functions, table-driven tests, no I/O |
| Unit | Wire protocol models; signature create/verify; JCS stability | Golden files |
| Integration | Repositories and every conditional transition, including lost races (two concurrent `assign`s, result vs. lease expiry) | Real Postgres 17 + pgvector in Docker, one schema per test run |
| Integration | Full job in **single mode** with a fake `LLMClient` returning canned outputs | `httpx.ASGITransport` against the public app |
| Integration | Fog mode with **simulated nodes**: an in-process gRPC client that opens real `Session` streams, with configurable latency, failure rate, wrong output and disconnects | Asserts on stats, decisions and job outcomes |
| Integration | `ingest` path: source download (auth, fetch limit, Range resume, SHA mismatch), document-error confirmation and contradiction (§16.3), text stored encrypted and absent from `task_payloads` | Simulated trusted nodes running the real handler on fixture PDFs/DOCX |
| Guard | The orchestrator package imports neither `fitz` (PyMuPDF), `docx` nor `pytesseract` outside `executors/local.py` | Import-linter rule in CI |
| Recovery | Kill the leader between every pair of stages; restart; the job completes and no succeeded task is re-run | Subprocess-based test |
| Security | Missing or forged proxy headers; a revoked node reconnecting; a replayed enrollment token; a bad result signature | Integration tests |
| Load | 200 jobs × 10 tasks against 20 simulated nodes; scheduler tick time and DB load | Separate marker, not run in CI by default |

## 23. Milestones and acceptance criteria

| # | Milestone | Done when |
|---|---|---|
| O1 | Skeleton | `python -m orchestrator` starts in single mode, migrations apply, `/readyz` is green, config errors are reported clearly. |
| O2 | Single mode end-to-end | With a fake LLM: `POST /v1/jobs` → `completed` with a stored profile, skills and embeddings. With the real cloud LLM: 10 sample CVs from `eval/dataset/cvs` complete with no `dead` tasks. |
| O3 | Durability | The recovery test passes: kill at any point → the job completes after restart, with no duplicate task rows and no succeeded task executed twice. |
| O4 | Site integration | The pyfac site uploads through Blob + Queue and shows status from webhooks: upload, replace, delete, `409` on concurrent upload, `413` over 8 MB. **With the orchestrator stopped**, uploads still succeed and show `processing`. After a restart they're processed with no duplicates. |
| O5 | Fog dispatch | Simulated nodes over gRPC `Session` streams (dev TLS, shared dev token instead of enrollment): tasks distributed, results accepted, lease expiry and reconnect reconciliation work. |
| O6 | Identity | Enrollment on 8444, mutual TLS on 8443, renewal, revocation (live `Session` aborted within 1 s), signed `Assign` and `Result`. |
| O7 | QoS | In the heterogeneous compose (fast / slow / flaky), after 50 jobs: the fast node runs ≥ 70 % of `segment` tasks; the flaky node is in cooldown or quarantine; no job fails while at least one healthy node or the local fallback is available; `/admin/decisions` explains each choice. |
| O8 | Hardening | Hedging, spot checks, webhooks, retention purge and metrics dashboards in place; the security tests pass. |

-- resume_extractor orchestrator schema (spec 01 §5). Vectors are vector(256): qwen3-embedding:0.6b
-- truncated to 256 dims (Matryoshka). Changing the embedding model or dimension needs a new migration.
CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS resume_extractor;
SET search_path = resume_extractor, public;

CREATE TABLE api_clients (
  id              uuid PRIMARY KEY,
  name            text NOT NULL,
  key_hash        bytea NOT NULL UNIQUE,
  scopes          text[] NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  revoked_at      timestamptz
);

CREATE TABLE jobs (
  id                uuid PRIMARY KEY,
  client_id         uuid REFERENCES api_clients(id),
  source            text NOT NULL,
  client_ref        text,
  status            text NOT NULL CHECK (status IN ('queued','running','completed','failed','cancelled')),
  phase             text NOT NULL DEFAULT 'scan',
  profile           text NOT NULL DEFAULT 'staged' CHECK (profile IN ('staged','one_shot')),
  priority          smallint NOT NULL DEFAULT 5 CHECK (priority BETWEEN 0 AND 9),
  pipeline_version  text NOT NULL,
  source_sha256     text NOT NULL,
  blob_key          text NOT NULL,
  content_type      text NOT NULL,
  size_bytes        integer NOT NULL,
  deadline_at       timestamptz NOT NULL,
  error_code        text,
  error_detail      text,
  warnings          text[] NOT NULL DEFAULT '{}',
  created_at        timestamptz NOT NULL DEFAULT now(),
  started_at        timestamptz,
  completed_at      timestamptz,
  updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX jobs_active_idx ON jobs (status) WHERE status IN ('queued','running');

CREATE TABLE job_documents (
  job_id          uuid PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  text_enc        bytea NOT NULL,
  line_count      integer NOT NULL,
  page_count      integer,
  ocr_used        boolean NOT NULL,
  status          text NOT NULL,
  source_attempt  uuid
);

CREATE TABLE nodes (
  id                  uuid PRIMARY KEY,
  display_name        text NOT NULL,
  owner               text,
  region              text NOT NULL DEFAULT 'tn',
  trust_tier          text NOT NULL CHECK (trust_tier IN ('trusted','standard','probation')),
  status              text NOT NULL CHECK (status IN ('active','suspect','offline','quarantined','revoked')),
  status_reason       text,
  status_changed_at   timestamptz NOT NULL DEFAULT now(),
  public_key_der      bytea,
  cert_serial         numeric,
  cert_sha256         bytea,
  cert_not_after      timestamptz,
  capabilities        jsonb NOT NULL DEFAULT '{}',
  agent_version       text NOT NULL DEFAULT '',
  probation_done      integer NOT NULL DEFAULT 0,
  enrolled_at         timestamptz NOT NULL DEFAULT now(),
  last_seen_at        timestamptz
);

CREATE TABLE tasks (
  id                 text PRIMARY KEY,
  job_id             uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  phase              text NOT NULL,
  type               text NOT NULL,
  segment_id         text,
  kind               text NOT NULL CHECK (kind IN ('internal','document','llm','embed')),
  status             text NOT NULL CHECK (status IN ('pending','ready','leased','running','succeeded','dead','cancelled')),
  priority           integer NOT NULL,
  requirements       jsonb NOT NULL DEFAULT '{}',
  depends_on         text[] NOT NULL DEFAULT '{}',
  dependency_mode    text NOT NULL DEFAULT 'succeeded' CHECK (dependency_mode IN ('succeeded','finished')),
  est_work_units     double precision NOT NULL DEFAULT 1,
  fog_attempts       smallint NOT NULL DEFAULT 0,
  local_attempts     smallint NOT NULL DEFAULT 0,
  force_local        boolean NOT NULL DEFAULT false,
  excluded_nodes     uuid[] NOT NULL DEFAULT '{}',
  hold_until         timestamptz,
  last_error         text,
  created_at         timestamptz NOT NULL DEFAULT now(),
  ready_at           timestamptz NOT NULL DEFAULT now(),
  first_started_at   timestamptz,
  finished_at        timestamptz
);
CREATE INDEX tasks_ready_idx   ON tasks (priority DESC, ready_at) WHERE status = 'ready';
CREATE INDEX tasks_job_idx     ON tasks (job_id);
CREATE INDEX tasks_pending_idx ON tasks (job_id) WHERE status = 'pending';

CREATE TABLE task_payloads (
  task_id            text PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
  input              jsonb NOT NULL,
  output             jsonb,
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
  lease_expires_at   timestamptz,
  exec_deadline      timestamptz,
  finished_at        timestamptz,
  duration_ms        integer,
  input_tokens       integer,
  output_tokens      integer,
  llm_calls          integer,
  model              text,
  error_code         text,
  validation_errors  jsonb,
  result_sha256      bytea,
  node_signature     bytea
);
CREATE INDEX attempts_active_lease_idx ON task_attempts (lease_expires_at) WHERE outcome = 'active';
CREATE INDEX attempts_active_node_idx  ON task_attempts (node_id) WHERE outcome = 'active';
CREATE INDEX attempts_task_idx         ON task_attempts (task_id);

CREATE TABLE enrollment_tokens (
  id            uuid PRIMARY KEY,
  token_hash    bytea NOT NULL UNIQUE,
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
  stats                 jsonb NOT NULL,
  updated_at            timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (node_id, task_type)
);

CREATE TABLE node_events (
  id        bigserial PRIMARY KEY,
  node_id   uuid REFERENCES nodes(id) ON DELETE CASCADE,
  at        timestamptz NOT NULL DEFAULT now(),
  kind      text NOT NULL,
  actor     text NOT NULL,
  detail    jsonb NOT NULL DEFAULT '{}'
);

-- ── Ontology (spec 01 §5.1) ────────────────────────────────────────────
CREATE TABLE ontology_revisions (
  id           serial PRIMARY KEY,
  sources      jsonb NOT NULL,
  stats        jsonb NOT NULL DEFAULT '{}',
  imported_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE ontology_sources (
  id           text PRIMARY KEY,
  path         text NOT NULL,
  sha256       text NOT NULL,
  language     text NOT NULL,
  imported_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE concepts (
  uri          text PRIMARY KEY,
  namespace    text NOT NULL CHECK (namespace IN ('esco','custom','external')),
  kind         text NOT NULL,
  description  jsonb NOT NULL DEFAULT '{}',
  revision_id  integer REFERENCES ontology_revisions(id)
);
CREATE INDEX concepts_kind_idx ON concepts (kind);

CREATE TABLE concept_labels (
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  language     text NOT NULL,
  label        text NOT NULL,
  label_type   text NOT NULL CHECK (label_type IN ('preferred','alternative','hidden')),
  normalized   text NOT NULL,
  source_id    text NOT NULL,
  PRIMARY KEY (concept_uri, language, label_type, label)
);
CREATE INDEX concept_labels_norm_idx ON concept_labels (normalized);

CREATE TABLE alias_bindings (
  normalized   text NOT NULL,
  label        text NOT NULL,
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  source_id    text NOT NULL,
  PRIMARY KEY (normalized, concept_uri)
);

CREATE TABLE concept_relations (
  subject      text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  predicate    text NOT NULL,
  object       text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  PRIMARY KEY (subject, predicate, object)
);

CREATE TABLE concept_embeddings (
  concept_uri  text NOT NULL REFERENCES concepts(uri) ON DELETE CASCADE,
  model        text NOT NULL,
  doc_sha256   text NOT NULL,
  document     text NOT NULL,
  vec          vector(256) NOT NULL,
  PRIMARY KEY (concept_uri, model)
);
CREATE INDEX concept_embeddings_hnsw ON concept_embeddings USING hnsw (vec vector_cosine_ops);

CREATE TABLE link_decisions (
  cache_key    text PRIMARY KEY,
  decision     jsonb NOT NULL,
  model        text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now()
);

-- ── Results ────────────────────────────────────────────────────────────
CREATE TABLE profiles (
  job_id             uuid PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  profile            jsonb NOT NULL,
  ontology_revision  integer,
  created_at         timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE profile_skills (
  job_id           uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  name             text NOT NULL,
  kind             text NOT NULL,
  concept_uri      text REFERENCES concepts(uri),
  link_status      text NOT NULL,
  link_method      text NOT NULL,
  explicit         boolean NOT NULL,
  years_estimated  real,
  last_used        text,
  strength         real,
  confidence       real NOT NULL,
  PRIMARY KEY (job_id, name)
);
CREATE INDEX profile_skills_concept_idx ON profile_skills (concept_uri);

CREATE TABLE skill_mentions (
  id             bigserial PRIMARY KEY,
  job_id         uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  surface_form   text NOT NULL,
  normalized     text NOT NULL,
  kind           text NOT NULL,
  evidence       text NOT NULL,
  explicit       boolean NOT NULL,
  confidence     real NOT NULL,
  source_stage   text NOT NULL,
  segment_id     text
);
CREATE INDEX skill_mentions_job_idx  ON skill_mentions (job_id);
CREATE INDEX skill_mentions_norm_idx ON skill_mentions (normalized);

CREATE TABLE embeddings (
  id        bigserial PRIMARY KEY,
  job_id    uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  kind      text NOT NULL,
  ref       text NOT NULL,
  model     text NOT NULL,
  vec       vector(256) NOT NULL
);
CREATE INDEX embeddings_job_idx ON embeddings (job_id);
CREATE INDEX embeddings_hnsw    ON embeddings USING hnsw (vec vector_cosine_ops);

CREATE TABLE webhook_outbox (
  id bigserial PRIMARY KEY,
  job_id uuid NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
  url text NOT NULL, body jsonb NOT NULL, attempts int NOT NULL DEFAULT 0,
  next_at timestamptz NOT NULL DEFAULT now(), delivered_at timestamptz, last_error text
);

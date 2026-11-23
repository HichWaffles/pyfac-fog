"""Orchestrator configuration (spec 01 §19), from environment variables or `.env`."""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from core.prompts import PROMPT_VERSION


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    mode: str = "fog"                                  # fog | single
    database_url: str = "postgresql://resume:resume@127.0.0.1:55432/resume_extractor"
    blob_dir: str = "data/blobs"
    blob_backend: str = "local"                        # local | azure
    azure_storage_connection_string: str = ""          # dev / Azurite; production uses the managed identity
    azure_storage_account_url: str = ""
    queue_account_url: str = ""
    inbox_backend: str = "none"                        # azure_queue | none (spec 01 §16.0)
    inbox_queue: str = "resume-submissions"
    inbox_poison_queue: str = "resume-submissions-poison"
    inbox_poll_s: float = 2.0
    inbox_visibility_s: int = 60
    inbox_alert_dequeue: int = 5                  # a message that failed this often is logged as an error (it stays queued)
    # Scale to zero (Container Apps, KEDA azure-queue rule): each submission's message stays in the queue, kept
    # invisible, until its job settles (done, failed, cancelled or stalled), so the queue length is "work in flight"
    # and the app is never scaled down mid-job. Off: the message is deleted once its job row exists.
    inbox_hold_until_settled: bool = False
    site_callback_url: str = ""                        # signed status webhooks to the pyfac site (spec 01 §17.2)
    site_callback_secret: str = ""
    pipeline_version: str = f"p{PROMPT_VERSION}"
    # Skill links, new tools and groups (orchestrator/broader.py, groups.py, implies.py): approved as the model proposes
    # them, an admin rejecting the wrong ones afterwards. Off: a second model call reviews each first.
    skill_links_auto_approve: bool = True
    # Runs the extractor starts itself (orchestrator/skill_links.py), checked at each CV upload: when the CVs uploaded
    # since the last run are at least SKILL_LINKS_AUTO_SHARE of all profiles (and at least SKILL_LINKS_AUTO_MIN_CVS),
    # or more than SKILL_LINKS_AUTO_DAYS went by. Off: only an admin starts one.
    skill_links_auto_run: bool = True
    skill_links_auto_min_cvs: int = 20
    skill_links_auto_share: float = 0.10
    skill_links_auto_days: float = 7.0
    skill_links_auto_limit: int = 40                    # skills each step asks about, as an admin's run

    # Models: the local executor (single mode / fallback) and the ontology index.
    ollama_url: str = "http://127.0.0.1:11434"
    llm_backend: str = "ollama"                        # ollama | openai
    llm_model: str = "qwen3:4b"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_context_tokens: int = 16384
    llm_reasoning_effort: str = "low"                  # openai reasoning models (GPT-5, o-series): minimal | low | …
    embed_model: str = "qwen3-embedding:0.6b"
    embed_dim: int = 256
    embed_keep_alive: str = "0"                        # unload after each call, so the LLM keeps the whole GPU
    # Where embeddings come from, independently of the LLM: empty = same backend as the LLM. In the cloud the LLM can
    # be an API (LLM_BACKEND=openai) while embeddings stay on our own model in an Ollama container (EMBED_BACKEND=
    # ollama at OLLAMA_URL), so vectors match the laptops' and the index needs no second key (decided 2026-10-15).
    embed_backend: str = ""                            # "" | ollama | openai
    embed_base_url: str = ""                           # openai embeddings: empty = LLM_BASE_URL
    embed_api_key: str = ""                            # openai embeddings: empty = LLM_API_KEY

    # Executors and scheduling (spec 01 §9–§10).
    local_concurrency: int = 2
    local_allowed_in_fog: bool = True
    local_fallback_types: str = "segment,one_shot,extract.*,merge,link_skills,summarize.*,review,cleanup,place,embed.*,offer_*"
    max_attempts: int = 3
    local_max_attempts: int = 2
    no_node_fallback_s: float = 30.0
    sched_tick_ms: int = 200
    heartbeat_interval_s: int = 10
    ack_timeout_s: int = 5
    exec_min_s: int = 600                         # a hung call, not a slow one: dead nodes are caught by the lease
    exec_factor: float = 3.0                      # × expected duration × (1 + attempts already on the node)
    job_system_retries: int = 5                   # failures on our side retried this often, then the job is 'stalled'
    system_retry_base_s: int = 300                # first wait before such a retry; doubles each time
    system_retry_max_s: int = 3600                # longest wait between retries
    job_deadline_s: int = 3600                    # a safety net for stuck jobs; a big CV on a busy laptop fleet takes 15–30 min
    affinity_bonus: float = 0.10
    explore_c: float = 0.1
    hedge_types: str = "ingest,segment,one_shot"
    hedge_min_s: float = 60.0                     # never hedge earlier, whatever the history says
    # Laptops' models. LLM quantisations we validated against the test CVs: a laptop declaring another gets no LLM
    # task (one declaring none runs the default tag, Q4_K_M). The embedding model's digest: a laptop must hold exactly
    # that build, since another quantisation gives slightly different vectors; empty = read it from Ollama at start
    # when embeddings run there, else not checked.
    llm_quantizations: str = "Q4_K_M,Q8_0"
    # The build this orchestrator runs (the commit its image was built from, FOG_BUILD, set by CI). A laptop on another
    # build gets no work until it updates (its updater follows the same release). Empty: no check (development).
    fog_build: str = ""
    # On shutdown (an update, docker stop), how long to let the steps running on the host itself finish first.
    stop_wait_s: float = 90.0
    embed_digest: str = ""
    review_profiles: bool = False                 # an LLM checks each profile against its CV (an extra call per CV)
    relink_max_active: int = 4                    # relink jobs at a time (spec 01 §6.6); 0 turns relinking off
    relink_poll_s: float = 60.0
    raw_retention_days: int = 30                  # text and task payloads of finished jobs (spec 01 §18)
    # The original CV file stays in blob storage indefinitely (decided 2026-10-15): the retention purge leaves it, and
    # only the student's own deletion (an `erase` from the site) or a malware verdict removes it. False: the file goes
    # with the text after RAW_RETENTION_DAYS, as before.
    keep_source_files: bool = True
    retention_poll_s: float = 3600.0

    # Limits and policies.
    max_file_bytes: int = 8 * 1024 * 1024
    max_pages: int = 15
    max_lines: int = 1500
    # A job posting or PFE book (profile offers): caps no real book reaches, so one is never refused for its length.
    # The file cap stays under clamd's default StreamMaxLength (100 MB).
    offer_max_file_bytes: int = 50 * 1024 * 1024
    offer_max_pages: int = 1000
    offer_max_lines: int = 100_000
    offer_deadline_s: int = 6 * 3600              # a long book is one reading per project, on the same laptop slots
    ocr_languages: str = "eng,fra"
    link_top_k: int = 5
    link_min_conf: float = 0.90
    link_batch: int = 8                                # mentions per link_skills task, at most …
    link_batch_tokens: int = 4000                      # … and an estimated prompt + output under the 4096 bucket
    scan_mode: str = "clamd"                           # clamd | off (dev only; refused in fog mode)
    clamd_host: str = "127.0.0.1"
    clamd_port: int = 53310
    clamd_wait_s: float = 240.0                       # a scan waits this long for clamd to finish starting
    data_encryption_key: str = ""                      # Fernet key; generated per process if empty (dev)

    # Network.
    api_host: str = "127.0.0.1"
    api_port: int = 8080
    grpc_host: str = "0.0.0.0"
    grpc_port: int = 8443
    grpc_enroll_port: int = 8444
    public_host: str = "localhost"
    pki_dir: str = "data/pki"
    dev_insecure_grpc: bool = False                    # plaintext gRPC + dev token; benchmarks on one machine only
    dev_node_token: str = "dev-token"
    api_key: str = ""                                  # empty = no auth, allowed only on a loopback API_HOST (dev)
    # The admin app's database login (role pyfac_admin, migration 0008): set here, the orchestrator gives the role this
    # password at start. Hex only (openssl rand -hex 24). Empty: the role stays unable to log in.
    admin_db_password: str = ""
    # pyfac-data-api's database login (role pyfac_data_api, migration 0009): the same, for the data API.
    data_api_db_password: str = ""
    # pyfac-retrieval's database login (role pyfac_retrieval, migration 0011): the same, for the recruiters' service.
    retrieval_db_password: str = ""
    # The orchestrator's own login (role pyfac_orchestrator): while DATABASE_URL is still the server's admin, the
    # orchestrator makes this role at start and hands it the schema; infra/switch-orchestrator-db.sh then points
    # DATABASE_URL at it. Hex only. Empty: nothing changes.
    orchestrator_db_password: str = ""
    health_snapshot_s: float = 60.0                    # how often the orchestrator records its own health for the admin app

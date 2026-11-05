# resume_extractor

Turns a CV (PDF or DOCX) into one structured, searchable candidate profile. The profile includes typed experiences, education and skills with evidence and ESCO links, written summaries, and embeddings.

**CV extraction for PYFAC, distributed across the team's laptops.** It was inspired by [TalentMatch](https://github.com/AymenBenJdidia/talent-matcher) (Aymen's system; cloned at `../talent-matcher`), which runs every stage on one machine: parse, extract, link to ESCO, then match students to job offers and PFE books. This project does the extraction part on its own terms: the laptops act as fog nodes coordinated by an orchestrator, so CV processing isn't bound to one machine's GPU. Its output is our own `CandidateProfile` (with ESCO links and search vectors); TalentMatch is not a dependency, and an optional export (§13) converts a profile into TalentMatch's file formats for anyone who wants to run its later phases.

It lives in the `pyfac-12` repository but runs as its own project, with its own Docker images, database schema and API. It replaces the earlier `resume_parser/`, `resume_service/` and `extractor-demo/` prototypes.

> **Status:** design + first code. The file → text code, evidence matching and schemas exist and are tested (§22). The rest of this README is the specification the code will follow.
>
> **Technical specifications** (implementation-level detail, these win over this overview if they disagree):
> - [Spec 01 – Orchestrator](specs/01-orchestrator.md)

---

## Contents

1. [What this system is (and isn't)](#1-what-this-system-is-and-isnt)
2. [Two deployment modes, one codebase](#2-two-deployment-modes-one-codebase)
3. [Vocabulary](#3-vocabulary)
4. [The pipeline](#4-the-pipeline)
5. [Skill harvesting at every step](#5-skill-harvesting-at-every-step)
6. [Data model](#6-data-model)
7. [The orchestrator](#7-the-orchestrator)
8. [Nodes](#8-nodes)
9. [Node authentication and trust](#9-node-authentication-and-trust)
10. [QoS and node selection](#10-qos-and-node-selection)
11. [Fault tolerance](#11-fault-tolerance)
12. [Single mode in detail](#12-single-mode-in-detail)
13. [APIs](#13-apis)
14. [Storage](#14-storage)
15. [Docker and local setup](#15-docker-and-local-setup)
16. [Observability](#16-observability)
17. [Evaluation: proving it substitutes a single LLM](#17-evaluation-proving-it-substitutes-a-single-llm)
18. [Folder layout](#18-folder-layout)
19. [Configuration reference](#19-configuration-reference)
20. [Build order](#20-build-order)
21. [Open questions](#21-open-questions)
22. [What was kept from the old prototypes](#22-what-was-kept-from-the-old-prototypes)

---

## 1. What this system is (and isn't)

The simplest way to extract a resume is to send the whole CV to one large cloud LLM with one big schema and get JSON back. That works, but:

- it's one long, expensive call that is slow and gets truncated on long CVs,
- a large output schema degrades extraction quality, because the model drops fields and mixes up sections,
- it can't use cheaper or local compute,
- and it gives no visibility into where each piece of information came from.

**This system is a substitute for that single LLM call.** It breaks the work into small, focused tasks: split the CV by matter, extract each matter separately, merge, summarise, and embed. The tasks can run on a fleet of fog nodes, **the team's laptops**, each running a modest local model (`qwen3:4b` class) in Docker, coordinated by an orchestrator.

Two constraints follow and run through the whole design:

1. **The output must be equivalent.** A job processed by the fog produces the same `CandidateProfile` schema, at equal or better quality, as a job processed by one cloud LLM. Section 17 describes how this is measured.
2. **The fog is optional.** The same code must run with **one server and one cloud LLM**, with no nodes, orchestrator networking or Docker fleet. The distributed parts are an *execution strategy*, not the business logic.

## 2. Two deployment modes, one codebase

| | `single` mode | `fog` mode |
|---|---|---|
| Processes | 1 server (API + pipeline + workers in-process) | 1 orchestrator + N nodes (Docker) |
| LLM | One cloud LLM endpoint | Each node's own model (local or proxied), with the cloud LLM as fallback |
| Embeddings | Cloud embedding API or local model in the server | Node-side embedding model |
| Executor | `LocalExecutor` (asyncio task pool) | `FogExecutor` (scheduler + node leasing) |
| Auth between components | n/a | mTLS + node identity |
| QoS / scheduling | n/a (FIFO with concurrency limit) | QoS-scored node selection |
| Database | Postgres (+ pgvector) | Postgres (+ pgvector) |

The design rule that makes this possible:

> **Stage handlers are pure functions.** Each handler has the shape `handle(input: TaskInput, ctx: Context) -> TaskOutput`. `ctx` gives access to an `LLMClient` and an `Embedder` and nothing else. A handler doesn't know whether it runs inside the orchestrator process, on a fog node, or on a laptop.

```
               ┌──────────────────────────── shared core ────────────────────────────┐
               │  schemas · prompts · stage handlers · DAG definition · merge logic  │
               └──────────────────────────────────┬──────────────────────────────────┘
                                                  │
                     ┌────────────────────────────┴────────────────────────────┐
                     ▼                                                         ▼
            LocalExecutor (single)                                   FogExecutor (fog)
     runs handlers in-process against                      serialises TaskInput, picks a node by
     the one cloud LLM                                     QoS, node runs the same handler and
                                                           returns TaskOutput
```

There is also a third, degenerate **`one_shot` profile** in single mode. It makes one LLM call with the full schema, exactly like the "naive" approach. It exists as the evaluation baseline and as a last-resort fallback (see §11 and §17).

## 3. Vocabulary

| Term | Meaning |
|---|---|
| **Job** | One CV submitted for processing. Has an id, a status and, once done, one `CandidateProfile`. |
| **Matter** | A thematic part of a CV: contact, summary, experience, education, projects, skills, certifications, languages, the activities (clubs and associations, volunteering, competitions, awards, training, publications), interests, other; plus `personal`, `references` and `page_furniture`, which are labelled but never extracted. |
| **Section** | A concrete span of CV text classified as one matter. A CV can have several sections of the same matter (e.g. "Work experience" and "Freelance"). |
| **Task** | One unit of work in the job's DAG, e.g. `extract.experience` for section #3. This is what gets sent to a node. ("One job per matter" in casual speech means **one task per section**.) |
| **Stage** | A step of the pipeline that a set of tasks belongs to (segment, extract, merge, summarise, embed, persist). |
| **Node** | A Docker container on some machine, enrolled with the orchestrator, that executes tasks. |
| **Lease** | A time-limited claim of a task by a node. If the lease expires, the task goes back to the queue. |
| **SkillMention** | A skill observed in a specific place in the CV, with evidence. Produced by almost every stage (see §5). |

## 4. The pipeline

Each job runs in **three phases**, and in the middle one **every segment of the CV is its own small multi-step job** that moves forward on its own (decided 2026-10-12; spec 01 §6). Every LLM, OCR and embedding step, and the merge, runs on nodes in fog mode. The orchestrator only scans, checks, cuts, looks things up in the ontology and saves; it never parses the CV file itself.

```mermaid
flowchart TD
    U[Upload CV] --> V[0. submit + malware scan<br/><i>site → queue → orchestrator + ClamAV</i>]
    V --> I[1. ingest, one trusted laptop<br/>file → numbered text → LLM split → self-check]
    I -->|one segment job per section / entry| S1
    I --> S2
    I --> S3
    I --> S4
    subgraph B[2. segment jobs, in parallel, each advancing on its own]
      S1[seg_1: extract.experience] --> V1[embed.segment]
      S2[seg_2: extract.experience] --> V2[embed.segment]
      S3[seg_3: extract.education] --> V3[embed.segment]
      S4[seg_4: extract.skills]
    end
    V1 & V2 & V3 & S4 -->|barrier: every segment finished| M[3. merge<br/><i>any node, no model</i>]
    M --> L[ESCO linking<br/><i>always on</i>]
    L --> SU[summarize ×3]
    SU --> EP[embed.profile<br/>summaries + skills]
    EP --> P[persist<br/><i>orchestrator, transactional</i>]
```

The same flow as messages between the orchestrator and the laptops. Every arrow to a laptop is an `Assign` on its gRPC session, and every arrow back is a signed `Result`. Which laptop gets each task is decided by QoS (§10); the same laptop may get several.

```mermaid
sequenceDiagram
    participant Site as pyfac site
    participant O as Orchestrator
    participant A as Laptop A
    participant B as Laptop B
    participant C as Laptop C
    participant DB as Postgres
    Site->>O: CV in Blob quarantine + queue message
    O->>O: scan (ClamAV + active-content rules) → clean/
    O->>A: ingest (file streamed by FetchSource)
    A-->>O: numbered text + split: one entry per section / job
    O->>O: check the split, cut the CV into segments
    par one job per segment, each on its own
        O->>A: extract.experience (seg 2)
        A-->>O: structured experience + skills
        O->>A: embed.segment (seg 2, affinity: same laptop)
    and
        O->>B: extract.education (seg 3)
        B-->>O: structured education + skills
    and
        O->>C: extract.skills (seg 4)
        C-->>O: skills
    end
    O->>B: merge (every segment result)
    B-->>O: one CandidateProfile
    O->>O: link_prepare (exact ESCO matches)
    O->>C: link_embed, then link_skills (validation)
    C-->>O: links
    O->>A: summarize ×3, embed.profile
    A-->>O: summaries, vectors
    O->>DB: persist (one transaction): profile, skills, mentions, vectors
    O-->>Site: signed webhook "ready"
```

### Stage 0 – submit, validate & malware scan (site → queue → orchestrator + ClamAV)

**Submitting doesn't need the orchestrator to be up.** Decision (2026-10-11): the site submits through an **Azure Storage Queue**, a durable inbox (spec 01 §16.0).

- **On the site:** check the size (8 MB) and the type from the bytes (`%PDF-`, or a ZIP containing `word/document.xml`). Stream the file into the Blob `quarantine` container, computing its SHA-256 on the way. Then put a small message on the `resume-submissions` queue: `{job_id, client_ref, blob_key, content_type, size_bytes, sha256}`, with no CV content and no file name. Blob first, then message, so a message never points to a missing file. The user immediately sees "processing".
- **If the orchestrator is down,** messages simply wait in the queue. They're never lost, and nothing has to be kept awake. **Nothing expires on a timer:** queue messages have no TTL, and quarantine has no lifecycle rule, so a submission and its file wait as long as it takes. Files leave quarantine only when the orchestrator acts on them (scanned and moved to `clean`, rejected, or erased).
- **The orchestrator drains the queue** at startup and every 2 s. It creates the job (idempotently by `job_id`, because a queue can deliver a message twice), then deletes the message. Only a message that can never be processed (unreadable, or breaking the submission rules) goes to the poison queue, which never expires either. A valid submission that fails, for example while Postgres is down, stays queued and is retried until it becomes a job; repeated failures are logged as errors.
- **Scan task, the first task of every job:**
  - DOCX: reject macros, ActiveX, embedded OLE objects, templates fetched from the network, and zip bombs. This is read from the ZIP listing, without parsing the document (`core/text/active_content.py`).
  - **Malware scan:** the file is scanned by **ClamAV** (`clamd` in its own container next to the orchestrator) while it's still in quarantine. Infected → the job fails with `malware_detected` and the file is deleted. Scanner down → retried, then the job fails; an unscanned file is **never** released (fail closed).
- Only a clean file is copied to the `clean` container, and the quarantine copy is deleted. Laptops can only download from `clean`, so **no teammate's laptop ever receives an unscanned file**.
- On the node, before any page is read or OCRed, PDFs with JavaScript, launch actions, RichMedia, XFA, or attached files other than plain data (`.xml/.json/.txt/.csv`) are rejected (`active_content`). Tuned on the 256 eval CVs: none is rejected. Antivirus only knows *known* malware, and a CV has no legitimate need for any of these.
- If the same file (SHA-256) was already processed with the same `pipeline_version`, the existing result can be reused (configurable).
- Never log file contents, only ids, sizes and outcomes.
- Other API clients can still upload directly with `POST /v1/jobs` when the orchestrator is up.

### Stage 1 – ingest: file → text, then the split (one trusted laptop)

- The **first node** of every job gets the file and turns it into text. The node downloads the file from the orchestrator over its authenticated connection (only while it holds the task) and checks its SHA-256 before parsing.
- PDF → positioned words put into **reading order** (multi-column CVs and full-width headings read correctly); scanned or mixed pages are OCRed with Tesseract and OCR words missing from the native layer are merged in; blank pages are skipped. DOCX → paragraphs and tables in document order. Implemented and tested in `core/text/` (ported from talent-matcher phase 1).
- Output is **line-numbered text**: `L001: John Doe`, `L002: Senior Backend Engineer`, … The line numbers are how later stages refer to spans without copying text.
- The node also reports file problems (`too_many_pages`, `encrypted_document`, `empty_document`, …). A second executor has to confirm a problem before the job fails, so one buggy node can't sink a job.
- This step sees the full raw CV, including all PII, so it only goes to `trusted`-tier nodes (§9.5). In single mode, the server's local executor runs the same handler.
- Parsing untrusted files is the riskiest code in the system, so it runs in the sandboxed node container and not in the orchestrator.

### Stage 1b – the split, inside `ingest`

On the same laptop, right after the text is ready (it's already in memory, and every job waits on this step), the model **labels every line** of the numbered text (prompt: [`core/prompts/segment.md`](core/prompts/segment.md)). The CV goes in windows of 80 lines, one call each. The first window also returns:

- **`ResumeGate`**: is this a CV at all? `resume | not_resume | uncertain` + confidence. A confident `not_resume` (≥ 0.80) ends the job; `uncertain` continues but the profile is flagged `review_required`.
- **`DocumentMetadata`**: full name, contact channels (email, phone, links), location, headline, the CV's language, an estimated seniority.

Each line gets one label: a matter (`experience`, `education`, `skills`, `associations`, `training`, `competitions`, …), `<matter>_start` for the first line of a job, degree or project, `contact` for the header, `personal` for personal details (date of birth, nationality, marital status, driving licence), `references` for referees, or `page_furniture` for running headers and page numbers. Code then derives the sections mechanically ([`split_from_labels`](core/segmentation.py)):

- a run of lines with the same label is a section, and the `_start` lines are its entries;
- **a matter that comes back after another label is the same part, continued**: a job cut by a page break, or a second skills list ("TOOLS") further down the CV. Its lines join the earlier segment of that matter, so **a segment can be spread over several places in the CV** (`Segment.ranges`);
- `page_furniture`, `personal` and `references` are never extracted: page furniture is noise, personal details (age, nationality) must not reach an index searched to match people, and references are other people's data.

The model never re-types CV content here, and coverage is 100 % by construction. Asking for one label per line replaced asking for section start lines (2026-10-13): with start lines, qwen3:4b sometimes returned a section per line. The laptop **checks its own split**: each label carries its line number, and a misnumbered window is asked again with the problem stated. If it still fails, the node returns the text anyway (the OCR work is kept), and the orchestrator retries only the split on another node. The orchestrator re-checks the result and **slices the original text itself**.

### Stage 2 – segment jobs (LLM + embedding, in parallel)

**One segment job per section, or per entry when a section was split into entries.** A CV with 4 jobs, 2 degrees, a skills block and a languages block gives 4 + 2 + 1 + 1 = 8 segment jobs. Each is a small chain, for example `extract.experience → embed.segment`, and **each advances on its own**: a short segment can be extracted and embedded while a long one is still being extracted on another laptop, and a failed segment never blocks the others. A follow-up step prefers the laptop that ran the previous step (its model is warm), but can move if that laptop is busy or gone.

Each task gets only:

- its own lines of text (with line numbers; possibly from several places in the CV),
- the matter-specific schema and **its own prompt** (one file per matter in [`core/prompts/extract/`](core/prompts/extract/)),
- a small read-only context block (name of the candidate is **not** included; the CV language and the document's date, if known, are), so relative dates like "3 years" can be resolved.

Each task returns a matter-specific object plus its own `skill_mentions[]`:

| Task | Output object | Notes |
|---|---|---|
| `extract.experience` | `Experience` (company, title, employment type, location, start/end, is_current, responsibilities, achievements with metrics, technologies) | One per entry. Long entries are fine; there's no cross-entry context to lose. |
| `extract.education` | `Education` (institution, degree, degree level, field, start/end, grade, highlights) | |
| `extract.projects` | `Project` (name, role, description, technologies, url) | |
| `extract.skills` | `SkillsBlock` (raw categorised list, stated proficiency if any) | The explicit skills section. |
| `extract.certifications` | `Certification[]` (name, issuer, date, expiry, credential id/url) | |
| `extract.languages` | `SpokenLanguage[]` (language, level normalised to CEFR when possible) | |
| `extract.associations` / `volunteering` / `competitions` / `awards` / `training` / `publications` | `Activity` entries (kind, name, organisation, role or result, start/end, description, highlights) | One prompt per kind. Each entry gets its own dates, so its skills get years: two years leading a club counts. |
| `extract.other` | `FreeformItem[]` | Catch-all so nothing is silently dropped. |

**What the model decides, and what code checks.** The model fills every field; code checks and asks again, it never writes content (§17):

- **Entries:** the model returns each job, degree or project with its `first_line`. Code cuts the part at those lines, so each entry gets its own dates and skills (`seg_4`, `seg_4.2`, …). A part with more date ranges than returned entries is asked again, naming the lines where entries start.
- **Values for indexing** come from closed lists in the schema: `employment_type`, `degree_level`, the location's ISO 3166-1 `country_code`, a language's ISO 639-1 `code` (stored with an English name).
- **Every key is required** in the grammar the output is constrained by (nullable keys may be `null`). With optional keys, qwen3:4b closed objects early and left out dates and degree levels it then wrote correctly once the keys were required.
- **Literal checks:** a company, title, school, degree or project name, a bullet or a quote that is not in the part's own lines is dropped. Before that, a name that fails the check is quoted back to the model once ("these values are not written this way in the lines: …"), because a 4B model sometimes breaks a name while copying it.

Small sections can be **batched** into one task (e.g. languages + certifications + awards) when they're each under `BATCH_MIN_TOKENS`, to avoid paying the per-task overhead for 3-line sections.

### Stage 3 – merge (deterministic, on a node)

Created once **every segment job has finished**, successfully or not. That's the pipeline's only barrier, because merging needs all the pieces. The orchestrator sends every segment result (and the numbered text) to one node as a `merge` task; it's pure computation with no model call, so any trusted node can take it, and the orchestrator runs it itself in single mode or when no node is free (decided 2026-10-12). The orchestrator checks the returned profile belongs to the job, then runs `link_prepare` itself: exact ontology matches and retrieval queries need the ontology tables.

- Assembles `CandidateProfile` from `DocumentMetadata` + all extract outputs, ordered by line position.
- Dates are normalised to `YYYY-MM`, experiences sorted, overlaps detected (concurrent roles are allowed, flagged, not "fixed").
- Collects **every `SkillMention` from every stage so far** into one list.
- Records provenance: every field keeps the `task_id`, `node_id` and source line range it came from.

### Stage 4 – link skills to ESCO (always on)

Every skill mention is mapped onto a shared ontology: **ESCO 1.2.1** (official EU skills classification, English + French, ≈14 000 skill concepts) plus a **local IT vocabulary** (`data/ontology/it_skills.json`) for tools ESCO lacks or only lists as examples of broader concepts (FastAPI, spaCy, PyQt, Solidity…). The design is taken from talent-matcher phase 3, which was validated on real PYFAC CVs. Engine-wise it's four stages (spec 01 §6.1):

1. **Exact linking (orchestrator):** mentions are grouped by normalised label, keeping `C++`/`C#`/`.NET` distinct, and looked up in the ontology labels. A unique ESCO preferred label wins, then a unique local preferred name, then a reviewed local alias (`k8s` → Kubernetes). ESCO alternative/hidden labels and collisions go to validation, because they often name *examples* of broader concepts.
2. **Retrieval (embed task + pgvector):** remaining mentions are embedded together with ±160 characters of CV context, and the 5 nearest concepts are retrieved.
3. **Validation (LLM task, batches of 8):** the model judges each candidate as `equivalent | broader | related | none | ambiguous`, and it can only pick a URI from the retrieved candidates (the schema is generated per task). A named technology may only link to a concept whose own name or curated alias matches it, so topic similarity can't turn "PyTorch" into "machine learning".
4. **Finalise (orchestrator):** a link is accepted only for `equivalent` with confidence ≥ 0.90. Everything else stays `unresolved`/`ambiguous`, with its candidates kept for review. **Related concepts never become skills.**

The orchestrator then **deterministically computes** per-skill facts that the LLM shouldn't guess:

- `first_used` / `last_used` from the dates of the experiences/projects that mention it,
- `years_estimated` = union of date ranges of the entries that mention it (no double counting of overlaps),
- `evidence_count`, `sources` (which matters it appeared in),
- `explicit` (named in the CV) vs inferred (only implied by a summary step),
- `confidence` (combined from mention confidences and evidence count).

### Stage 5 – summarize (LLM, fan-out ×3)

Input is the **structured profile**, not the raw CV. That keeps prompts short and summaries grounded in validated data.

| Task | Produces |
|---|---|
| `summarize.experience` | A 3–6 sentence narrative of the career: trajectory, domains, seniority, scale of responsibility. |
| `summarize.activity` | Summary of non-employment activity: projects, open source, clubs, volunteering, competitions, awards, training, publications. Empty string if there is none. |
| `summarize.profile` | Short headline-style summary (≤ 60 words). |

The briefs are in `SUMMARY_RULES` ([`core/prompts/__init__.py`](core/prompts/__init__.py)). A summary that repeats its brief or copies the digest is asked again, and so is an experience summary that doesn't write each employer's name as the profile does.

Each may emit **inferred** `SkillMention`s (e.g. "led a team of 8" → `Team leadership`), which are flagged `inferred=true` and only kept if `confidence ≥ INFERRED_SKILL_MIN_CONF`.

### Stage 5a – place (LLM, beside the summaries)

Advice for the student, never evidence ([`core/placement.py`](core/placement.py), prompt [`place.md`](core/prompts/place.md)). A technology the CV only lists (in a skills section, the header or the summary) but no job, project, degree, certification or activity shows is *listed-only*: it gets no years, and the student is better off saying where they used it. Two layers:

- **Code, at merge (`check.stated`).** A listed technology that an entry writes after all, but whose extraction left it out, becomes a mention of that entry, dated and counted like any other. A name that is a plain word ("Python", "Express", "C") counts only as the skills list writes it, so "express delivery" or "C'est" is not one; a name prose never spells ("MySQL", "Node.js", "Power BI") counts in any case.
- **The model (`place`).** For the listed-only technologies that remain, the model gets the CV's jobs and projects with their own lines and says which entries each was *likely used in*, quoting the words that describe the work ("site de réservation de restaurants" for HTML). Code keeps a placement only if its quote is in that entry; a quote that names the skill itself is `stated`, else `plausible`. No fit is the normal answer. Three guards follow, each from a mistake qwen3:4b made on the Tunisian set: a quote made only of employers, job titles and words like "Stage d'été" describes no work ("DSlab"); a skill whose group of alike skills has a member the entry names is not placed there (Angular in a project built with React; the groups only, since ESCO's parents put HTML, Angular and Django together); and an entry given more than six placements in one answer, or four with the same reasoning, keeps none (twelve skills, SolidWorks to PHP, on one image-classification project). The placements go on the skill (`Skill.placements`) and add no years, strength or recency. A failed `place` is a warning (`place_failed`), not a failure; a relink keeps each skill's placements.

`python -m bench.placement --tunisian` runs both layers on a stored run's profiles without extracting again (aggregates in `bench/results/`, per-CV source and JSON kept private).

### Stage 5b – review (optional, `REVIEW_PROFILES=true`)

One more LLM task, run on a node beside `embed.profile`: the model reads the numbered CV and the extracted profile (with its summaries) and reports problems ([`core/prompts/review.md`](core/prompts/review.md)): a missing or invented entry, a value on the wrong entry, a misfiled bullet, a phrase listed as a skill, an unfaithful summary. Each issue names its place in the profile and, when there is one, its CV line. The verdict is `ok | minor | major`; `major` sets `review_required`. The review is stored on the profile (`CandidateProfile.review`) and does not change it. Each issue must quote the CV words and the profile value it concerns; code drops an issue whose quotes aren't in the CV or the profile, or show no difference (the same text, or the same date written two ways), and a verdict left with no issue becomes `ok`. Before that check, qwen3:4b returned `major` on all three correct golden profiles, with up to 15 issues that each quoted two identical values.

**How much to trust it (qwen3:4b, 2026-10-14):** on the three correct profiles it now returns `ok`. On a fictional profile with planted mistakes it caught an invented school and a made-up summary ("led teams at Google"), but missed a dropped internship and a bullet moved to the wrong job: a 4B model finds wrong values better than missing ones. It costs one call per CV (15–40 s), so it is off by default. `bench.golden` turns it on and reports it; `--strict-review` also fails on `major`.

### Stage 6 – embed.profile

One task that produces the vectors used for search ([`profile_embed_items`](orchestrator/pipeline.py)):

- **`candidate`**: the default "find people like this / match this job" vector, built from the summaries and the skills: the headline, the three summaries, and the strongest skills with their computed years and whether they are current ("Python (4.5 years, current), React (3 years) …", [`candidate_embed_texts`](core/merge.py)). Two candidates who both list Python, one for five years and one for a course, land in different places.
- **`skills`**: the same skill line on its own, for skill-led queries.
- **each summary** (`experience`, `activity`, `profile`);
- **each entry**: jobs, degrees, projects, certifications and activities, from their names and their own words. Most are embedded by their own segment job (`embed.segment`) as soon as they're extracted; this step covers batched sections and extra entries found inside a segment.
- **each unlinked skill**, from the CV's word for it and its context ("Skill: Odoo / CV context: customised Odoo modules for invoicing"). A skill linked to ESCO is found by its concept id; a vector of its bare label was the same for every candidate, so none is stored.

The embedding model and dimension are pinned per `pipeline_version`; mixing models in one vector index is forbidden.

Production embeds with Azure's `text-embedding-3-large` at 256 dimensions; laptops and local runs use
`qwen3-embedding:0.6b`. Measured on production's model (2026-10-28, [`embed-eval.md`](bench/results/embed-eval.md),
[`embedding-compare.md`](bench/results/embedding-compare.md)):

- **ESCO linking sends the Qwen instruction only to Qwen** (`ontology.query_text`). `text-embedding-3-large` reads it
  as words: at 256 dimensions, recall@5 of students' skill names went from 0.75 with it to 0.95 without, and of French
  aliases from 0.77 to 0.92. Skills linked before this change keep their links until a relink run.
- **The search's skill and role prefixes stay**: with or without them, the fused search scores the same on either
  model (nDCG@10 0.63 / 0.64 condensed).
- **256 dimensions stay for now**: 1024 helps the dense channels alone (cosine nDCG@10 0.50 → 0.62) and ESCO recall@5
  a little (0.95 → 0.98), but not the fused search, and it would mean new vector columns and re-embedding everything.
  Worth another look once the bench has team grades for the students production's model brings up.

### Stage 7 – persist (deterministic, transactional)

In **one database transaction**:

1. write the final `CandidateProfile` JSON,
2. write skill rows and vectors, summary vectors, experience vectors,
3. set `job.status = completed`, `job.completed_at = now()`.

**A job is only `completed` once this transaction commits.** Before that, a crash at any point leaves the job resumable from the last completed stage, because each task's output is stored when it succeeds.

### Job postings and PFE books (profile `offers`)

A second kind of document through the same pipeline: a job posting, an internship offer, or a PFE book (a company's
catalogue of final-year projects), uploaded by a sponsor's recruiter on the recruiting site (PDF, DOCX, or pasted text).
Scan and text extraction are the CV's; then [`core/offers.py`](core/offers.py):

1. **`offer_split`** (LLM): which lines are context (the organisation, why join, how to apply: true of every offer) and
   which are each offer, every range of it (a PFE book lists a project on an overview page and on its own page). The
   text carries `--- page N ---` markers: a book gives each project its own page. Checked by code: ranges inside the
   document, offers not overlapping, each title found in its own lines; a rejected split is asked again with what was
   wrong.
2. **`offer_extract`** (LLM, one per offer, in parallel): role, contract (PFE, internship, job), places, duration,
   location, statuses, fields of study, years, languages, requirements (`must` / `nice`, each with its `kind`:
   technology, technique, domain or feature), either-or groups, topics, a summary. Every requirement quotes the
   document; code drops what it can't find, and a requirement the model calls a domain or a feature becomes a topic.
3. **`embed.offer`** and **`offer_persist`**: each offer's vector (title, role, summary, skills, topics), its
   requirements linked to the ontology by exact label, stored in `offers` (migration 0015).

The recruiting site ranks the sponsor's pool against an offer with the search's own ranking
([`retrieval/ranking.py`](retrieval/ranking.py)): must-haves first (they rank, never filter), then the fused channels.
Recruiters can correct what an offer asks for; the reading is kept beside their corrections. A requirement's label
that is only an alternative of several concepts takes the one it spells out ("OCR" → OCR software, not computer
vision).

### Skills' hierarchy in matching (migration 0016)

Recruiting's matching ([`retrieval/skills.py`](retrieval/skills.py)) reads ESCO's BROADER links: a narrower skill
implies the broader one (a student who lists TensorFlow has machine learning), and a skill under the same specific
parent as one asked (or that parent itself) is *near* it: it lifts a student in the skills channel at half weight and
never counts as having the skill. Only the skills list counts, never a word in a title. ESCO's education-field groups
(ISCED-F) and parents of more than 40 skills are catch-alls and make nothing near.

ESCO files many IT skills only under such catch-alls (nothing says OCR is computer vision), so
[`orchestrator/broader.py`](orchestrator/broader.py) fills the gaps: for IT skills students list or offers ask for
with no specific parent, the model picks what each is a kind or a part of among knowledge areas that share one of its
names or are nearest by vector, saying why and whether it holds. A second, independent call reviews each proposal
(migration 0017): which of the two is the narrower skill, asked once each way round, approved only when both answers
agree, with how many students list each skill as a hint. Nobody has to approve anything: an admin may overrule a
decision on the admin app's **Skill links** page, and theirs is final (`POST /admin/skill-links/propose` starts a
run of every step, the tools and groups below first). The extractor also starts a run itself, checked at each CV
upload ([`orchestrator/skill_links.py`](orchestrator/skill_links.py)): when the CVs uploaded since the last run are
at least 10 % of all profiles (and at least 20), or more than a week went by. Every run is recorded in
`skill_link_runs`, one at a time.

Since 2026-10-26 there is no review by default: `SKILL_LINKS_AUTO_APPROVE` (on) approves every proposal of a run as
it is made (`reviewed_by = 'auto'`), links, tools, groups and members alike, except a link whose opposite counts
already; an admin rejects the wrong ones afterwards. Off, the second call reviews as described here. The admin app's
**Ontology** page draws the whole ontology as nested circles, with what the model added in its own colour.

### New tools and groups of alike skills (migration 0020)

Two more gaps, filled the same way by [`orchestrator/groups.py`](orchestrator/groups.py): a model proposes, a second
independent call reviews, an admin may overrule on the **Skill links** page.

- **New tools.** Names students (and offers) write that link to nothing, used at least twice ("Vercel"): the model
  says whether each is a named technology (with its names, other spellings and what it is), one the ontology knows
  under another name, or not a tool. An approved tool becomes a `custom:tool:` concept with every spelling students
  used, and a CV skill of that name matches it by name, without reading any CV again.
- **Groups of alike skills.** Skills that do the same job, so one can stand in for another (Firebase, Supabase,
  Appwrite: backend-as-a-service). A group is a `custom:group:` concept and its members its children, so matching
  makes members near each other with no code of its own. Not pairwise "similar to" links: Firebase is in two groups
  (backend-as-a-service, web hosting and deployment) without Supabase and Vercel being near each other. The model
  joins a skill to at most two existing groups or proposes a new one; the reviewer rejects groups that are too broad
  ("cloud tools"), duplicates (whose members move to the group they duplicate) and memberships of tools merely used
  together. The local vocabulary seeds the first two groups.

Every link matching uses is in one view, `skill_hierarchy`: ESCO's, approved broader links and approved members of
approved groups.

### Implies links (migration 0022)

A skill can need another without being a kind of it: React is built on JavaScript, Flutter apps are written in Dart,
PostgreSQL speaks SQL, TypeScript is a superset of JavaScript. [`orchestrator/implies.py`](orchestrator/implies.py)
asks the model, for each IT skill in use, which other IT skills in use it can't be used without (the ones its
description names first, then the nearest by vector), at most two, with the test "can someone have it without
that?": Docker doesn't imply Linux, Jupyter doesn't imply Python. Approved as proposed like the rest (off, a second
call answers yes or no); an admin may reject, approve or add one by hand on the **Skill links** page.

In matching an implies link counts exactly like a narrower skill: asked for JavaScript, a student who lists React has
it, at React's strength, and the recruiter sees "as React". Chains are followed through both kinds of link (Next.js
→ React → JavaScript → computer programming). Unlike "is a kind of", it makes nothing near: React and Node.js both
imply JavaScript without being alike. Approved links are in `skill_implications`.

The hierarchy and each label's linking are held in memory by pyfac-retrieval; one small query a minute checks for an
ontology import or a new decision, so an approved link counts within a minute and searches touch no ontology table.

## 5. Skill harvesting at every step

Skills are collected **throughout** the pipeline, not only from the "Skills" section, because the most credible skill evidence is usually inside experience bullets.

| Stage | Where skills come from | `source_stage` | Typical confidence |
|---|---|---|---|
| segment | headline, summary/profile paragraph, unsectioned text | `segment` | medium |
| extract.skills | the explicit skills section | `extract.skills` | high (explicit), no usage evidence |
| extract.experience | technologies + skills demonstrated in bullets | `extract.experience` | high (explicit with context) |
| extract.projects | project stack | `extract.projects` | high |
| extract.education | coursework, thesis topic | `extract.education` | medium |
| extract.certifications | the certified skill (e.g. AWS SA → AWS) | `extract.certifications` | high |
| summarize.* | inferred soft/leadership/domain skills | `summarize.*` | low–medium, `inferred=true` |
| merge | a listed technology an entry names but its extraction missed | `check.stated` | high |

Every mention carries evidence:

```jsonc
{
  "surface_form": "k8s",
  "source_stage": "extract.experience",
  "source_ref": { "section_id": "sec_3", "entry_index": 1, "lines": [41, 47] },
  "evidence": "Migrated 40 services to k8s on GKE",
  "explicit": true,
  "inferred": false,
  "proficiency_hint": null,
  "confidence": 0.92
}
```

**Evidence check (anti-hallucination):** for `explicit` mentions, the orchestrator verifies that `evidence` appears **literally** in the source lines (`core/evidence.py`). Whitespace and case may differ but words may not, and `+`/`#` count as part of a word, so "C" is never evidence for "C++". Mentions that fail are dropped and count as a quality strike against the node that produced them (§10). The same check applies to quoted fields such as responsibilities and achievements.

The prompt rules for skills (`core/prompts/skills_rules.md`) come from talent-matcher's tuning on real PYFAC CVs: headings like "Web frontend" or "Outils DevOps" are categories, not skills, and each item under them counts; compound phrases are split ("3D modeling with SolidWorks" → 3D modeling + SolidWorks); job titles, degrees, project names, spoken languages and hobbies are not skills; and a skill is never inferred from a role title.

## 6. Data model

### 6.1 Final output: `CandidateProfile`

```text
CandidateProfile
├── job_id, pipeline_version, schema_version, source_sha256, cv_language
├── metadata: DocumentMetadata          (name, contacts, location, headline, seniority, total_years)
├── experiences:   Experience[]
├── education:     Education[]
├── projects:      Project[]
├── certifications: Certification[]
├── languages:     SpokenLanguage[]
├── activities:    Activity[]           (clubs, volunteering, competitions, awards, training, publications)
├── interests / other: lists
├── skills:        Skill[]              (canonical, with evidence, years, recency, explicit/inferred)
├── summaries:     { experience, activity, profile }
├── embeddings:    references only (vector ids), vectors live in pgvector
└── provenance:    { field_path → { task_id, node_id, lines } }
```

All schemas are Pydantic v2 models in `core/schemas/`, versioned by `SCHEMA_VERSION`. The JSON Schema for each LLM output is generated from the same models and passed to the LLM as the structured output format.

### 6.2 Orchestration state

```text
Job       (id, status, priority, source_sha256, blob_uri, pipeline_version,
           created_at, started_at, completed_at, error)

Task      (id, job_id, stage, type, ref{section_id, entry_index}, kind, status,
           priority, requirements{min_context, pii, model_tier, region, …},
           fog_attempts, local_attempts, force_local, excluded_nodes[],
           hold_until, created_at, ready_at, finished_at)

TaskAttempt (id, task_id, executor, node_id?, purpose(primary|hedge|spot_check),
             outcome, lease_expires_at, exec_deadline, duration_ms,
             input_tokens, output_tokens, validation_errors, signature)

Node      (id, display_name, owner, region, trust_tier, status,
           cert_fingerprint, cert_expires_at, capabilities{...},
           registered_at, last_heartbeat_at)

NodeStats (node_id, task_type, window, successes, failures, timeouts,
           validation_failures, ewma_latency_ms, ewma_tokens_per_s,
           p95_latency_ms, agreement_rate, updated_at)
```

Statuses:

- **Job:** `queued → running → completed | failed | cancelled`
- **Task:** `ready → leased → running → succeeded | dead | cancelled`. A failed attempt sends the task back to `ready` while retries remain.

Task ids are **deterministic**: `sha256(job_id : type : section_id : entry_index : schema_version)`. Re-creating a job's DAG after a crash produces the same ids, so tasks that already succeeded are found and reused instead of being run again.

The DAG runs as **dependencies**: a task is `ready` when the tasks it depends on have succeeded (inside a segment job), or have all finished (the barrier before merging). Fan-out happens inside a stage. Spec 01 §6 has the stage table and the policy for failed tasks in each stage.

## 7. The orchestrator

A single Python service (FastAPI + asyncio) with these internal components:

| Component | Responsibility |
|---|---|
| **Public API** | Job submission, status, results (§13). |
| **DAG engine** | Creates the task graph for a job, expands fan-out after `segment`, marks tasks `ready`, runs the deterministic stages (merge, persist) itself. |
| **Task queue** | Postgres table + `SELECT … FOR UPDATE SKIP LOCKED`. No extra broker needed at this scale. Redis Streams can replace it later behind the same interface. |
| **Scheduler** | Matches `ready` tasks to nodes using the QoS score (§10). |
| **Node registry** | Enrollment, certificates, heartbeats, status (`active`, `suspect`, `offline`, `quarantined`, `revoked`). |
| **QoS tracker** | Updates `NodeStats` after every attempt and every heartbeat. |
| **Validator** | Schema validation, range checks, evidence checks on every task output before it's accepted. |
| **Fallback executor** | A built-in `LocalExecutor` pointed at the cloud LLM, used when no node qualifies or a task keeps failing (§11). |

The orchestrator is stateless apart from Postgres and blob storage. Several API replicas can run; only one **scheduler leader** runs at a time, chosen with a Postgres advisory lock.

### 7.1 How tasks reach nodes

Fog nodes are often behind NAT, so **nodes connect out to the orchestrator**. They never accept inbound connections.

- Each node holds one long-lived gRPC `Session` stream over mutual TLS and announces its free slots.
- The **scheduler, not the node, decides the assignment.** On each scheduling tick (event-driven, plus every 500 ms):
  1. take the `ready` tasks ordered by **task priority** (below),
  2. for each task, compute the set of eligible nodes with a free slot and score them (§10),
  3. assign the task to the winning node, create a lease, push the task down that node's connection.
- A node that polls but isn't the best candidate for anything simply gets nothing this tick. That's how QoS turns into priority.

**Task priority** (which task gets scheduled first):

```
task_priority = job.priority * 100
              + critical_path_bonus      # ingest > segment > extract > embed.segment > link > summarize > embed.profile
              + age_seconds / AGING_DIV  # prevents starvation of old jobs
```

`segment` blocks the entire fan-out of a job, so it gets both the highest task priority and a QoS weighting that favours fast, reliable nodes (§10.4).

## 8. Nodes

A node is one of the **two laptop images** plus configuration: `resume-node-llm` (documents, splitting, extraction, summaries, review, link judging) or `resume-node-embed` (embedding tasks only, with no OCR). A laptop runs either or both, each as its own node with its own identity; the orchestrator gives each node only the task types it advertises, and a node whose embedding model or size differs from the orchestrator's (`EMBED_MODEL`, `EMBED_DIM`) gets no embedding task, since its vectors could not be compared with the index (decided 2026-10-15). Inside each:

- **Node agent**: enrollment, mTLS connection, heartbeat, lease handling, result signing and upload.
- **The same stage handlers as the orchestrator** (shared `core` package).
- **An LLM backend**, one of:
  - a local model server (Ollama, vLLM or llama.cpp server), run as a sidecar container,
  - a cloud API through the node (a "proxy node", useful for testing or for paid capacity).
- **An embedding backend**: the same Ollama, with `qwen3-embedding:0.6b` (256 dimensions).
- **A document toolchain** (PyMuPDF, python-docx, Tesseract with `eng`/`fra`) for `ingest`. Trusted nodes need it; other nodes may leave out `ingest` from their `task_types`.

The image is built from [`node/Dockerfile`](node/Dockerfile) (≈430 MB: Python 3.12 slim, Tesseract, the agent and `core`; no model). The model lives in Ollama, outside the image, and is pulled on first start.

### 8.1 Capabilities a node advertises

Sent at enrollment and updated by heartbeat:

```jsonc
{
  "task_types": ["ingest", "segment", "extract.*", "summarize.*", "embed"],
  "documents": { "formats": ["application/pdf", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"],
                 "max_bytes": 8388608, "ocr_languages": ["eng", "fra", "ara"] },
  "llm": { "model": "qwen3:4b", "context_tokens": 16384, "structured_output": true, "model_tier": "small" },
  "embedder": { "model": "qwen3-embedding:0.6b", "dim": 256 },
  "max_concurrency": 2,
  "hardware": { "cpu_cores": 8, "ram_gb": 32, "gpu": "RTX 3060 12GB" },
  "region": "tn-tunis",
  "power": "mains",            // or "battery"
  "cost_per_1k_tokens": 0.0,   // optional, for paid nodes
  "agent_version": "1.0.0",
  "pipeline_versions": ["2026.10"]
}
```

### 8.2 Heartbeat

Every `HEARTBEAT_INTERVAL` (default 10 s) the node sends: in-flight leases (which also extends them), free slots, CPU/GPU/RAM utilisation, battery (`level`, `charging`) on laptops, the latest measured RTT, and queue length of the local model server.

- 3 missed heartbeats → `suspect` (no new assignments).
- 6 missed heartbeats → `offline`; its leases are revoked and tasks go back to `ready`.

### 8.3 Container hardening

- Runs as a non-root user (uid 10001) with a read-only root filesystem and `tmpfs` for scratch (`/tmp`, where Tesseract renders scanned pages).
- `cap_drop: [ALL]`, `no-new-privileges`.
- No inbound ports. Egress only to the orchestrator and to Ollama.
- Task inputs and outputs live only in memory. The only volume is `/data`: the node's key and certificate.
- `docker stop` sends SIGTERM: the agent stops taking work and hands running attempts back (`released`). That costs the task no retry and the node no QoS penalty (spec 01 §13.5).
- Healthcheck: the agent touches `/data/health` with every heartbeat; the container is unhealthy when the last one is older than 90 s.
- Not done yet: image signing (cosign) and an `agent_version` allow-list.

### 8.4 Laptops as nodes

The fleet is the team's own laptops, not dedicated servers. That shapes several choices:

| Laptop reality | How the design handles it |
|---|---|
| Windows, macOS and Linux, mixed GPUs or none | The node is a Docker container ([`node/docker-compose.yml`](node/docker-compose.yml)). The LLM runs in **Ollama**: bundled as a container on an NVIDIA GPU (`COMPOSE_PROFILES=nvidia`, Windows/WSL2 or Linux) or on the CPU (`cpu`), or the laptop's own Ollama reached at `host.docker.internal:11434` (macOS, AMD GPUs on Windows, or a teammate who already has it). Capabilities report what's actually there, and QoS measures real speed. |
| Lids close, laptops sleep, Wi-Fi changes, people go home | Nodes only connect outwards and reconnect with backoff. A sleeping laptop just misses heartbeats: its leases expire within ~30 s and its tasks move to another node (§11). On wake, reconnect reconciliation drops stale work (spec 01 §12.4). Frequent disappearing lowers availability `A`, so flaky laptops get fewer critical-path tasks. |
| The owner is using the laptop | `max_concurrency` defaults to 1. `node pause` / `node resume` (CLI or tray) stop new work without dropping what's running. Heavy use by other processes shows up as utilisation and lowers load `L`. Thermal throttling shows up as lower measured throughput `S`. |
| Running on battery | Battery is reported in heartbeats (inside the container too on Linux and on Windows, where WSL2 mirrors the host battery; not on macOS). A laptop on battery below `NODE_MIN_BATTERY` (30 %) and not charging gets no new tasks (hard filter). Above that, battery power halves its cost factor `C`. |
| Laptops get lost or borrowed | Task data stays in memory only and is never written to disk; the file for `ingest` is downloaded into memory. Certificates expire within 24 h, and a lost laptop is revoked with one admin call. |
| Laptops are on campus or home networks | The orchestrator must be reachable from all of them: a public host behind TLS, or a team VPN such as Tailscale. Nodes need no inbound ports. |

**Joining a laptop to the fleet** (from `resume_extractor/node/`):

1. An admin creates a one-time token per worker the laptop will run: `POST /admin/enrollment-tokens` (`display_name`, `trust_tier`).
2. `cp .env.example .env`, then set `ORCHESTRATOR_HOST`, `NODE_NAME`, `LLM_ENROLLMENT_TOKEN` and/or `EMBED_ENROLLMENT_TOKEN`, and `COMPOSE_PROFILES`: `llm` and/or `embed` for the workers, plus `nvidia` or `cpu` for where the LLM runs (e.g. `llm,nvidia,embed`; `embed` alone for a laptop without a usable GPU).
3. Put the orchestrator's `ca.crt` (public, from `data/pki/`) in `node/config/`.
4. `docker compose pull && docker compose up -d` (images from GitHub Container Registry, built by `.github/workflows/containers.yml`; `--build` builds them locally). First start: the LLM worker's Ollama pulls `qwen3:4b` (~2.5 GB) and the embedding worker's own CPU Ollama pulls `qwen3-embedding:0.6b` (~0.6 GB), so the two models never share the GPU. Each worker enrolls over TLS (port 8444), stores its key and certificate on its own volume (`identity-llm`, `identity-embed`), then keeps one mutual-TLS session open (port 8443). Later starts reconnect directly; `restart: unless-stopped` brings them back after a reboot.

**Trust:** a teammate's laptop is enrolled by an admin and, once someone has checked it, promoted to `trusted`. It can then take `ingest` and `segment` and see raw CV text, as team members already do when running TalentMatch locally. A laptop from outside the team stays `standard`, receives redacted inputs only, and is spot-checked (§9.5).

## 9. Node authentication and trust

### 9.1 Enrollment (once per node)

```mermaid
sequenceDiagram
    participant Admin
    participant O as Orchestrator
    participant N as Node
    Admin->>O: POST /admin/enrollment-tokens {trust_tier, region, ttl=1h}
    O-->>Admin: one-time token
    Admin->>N: start container with ENROLLMENT_TOKEN
    N->>N: generate ECDSA P-256 keypair (private key never leaves the node volume)
    N->>O: gRPC Enroll {token, CSR, capabilities} (port 8444, server-auth TLS only)
    O->>O: verify token (unused, unexpired), assign node_id + tier
    O-->>N: client certificate (CN=node_id, TTL 24h) + CA bundle
    N->>O: connect with mTLS from now on
```

- Enrollment tokens are single-use, short-lived, and bound to a trust tier and region.
- The orchestrator runs a small **internal CA** (e.g. `step-ca`, or a self-managed CA key for dev). Node certificates are **short-lived (24 h)** and renewed automatically by the agent at ~⅔ of their lifetime using the current cert, so a stolen certificate is useless within a day.
- Nodes pin the orchestrator's CA and refuse anything else.

### 9.2 Every request

- **mTLS** on every connection. The node id comes from the client certificate, never from a request body.
- The node's certificate fingerprint must match the registry and the node must be `active` or `suspect`.

### 9.3 Task and result integrity

- Each task message is **signed by the orchestrator**. Nodes reject unsigned or wrongly-signed tasks.
- Each result is **signed by the node's key** over `(task_id, attempt, sha256(output))`. Results are therefore attributable, and a forged or tampered result is detectable afterwards.
- Results for a task the node doesn't hold a valid lease on are rejected.

### 9.4 Revocation and quarantine

- `POST /admin/nodes/{id}/revoke` adds the cert to the revocation list and closes the connection immediately.
- Automatic **quarantine** happens on a bad signature, repeated evidence-check failures, or an agreement rate below threshold (§10.2). A quarantined node gets no tasks until an admin reviews it.

### 9.5 Trust tiers and PII

CVs are personal data. Not every node should see everything.

| Tier | Who | May receive |
|---|---|---|
| `trusted` | machines operated by the project | anything, including raw full text and contact info |
| `standard` | enrolled partner/volunteer machines | section slices with **PII redacted** |
| `probation` | new nodes, first `PROBATION_TASKS` tasks | redacted slices, and their results are always cross-checked |

Redaction before dispatch to non-trusted nodes: emails, phone numbers, URLs, street addresses and the candidate's name (known from `segment`) are replaced with stable placeholders (`<EMAIL_1>`, `<NAME>`). The orchestrator restores them on merge. `ingest` and `segment` see the whole document, so they require `trusted` by default.

## 10. QoS and node selection

Selection happens in two steps: **hard filters** decide who *may* run a task, then a **score** decides who *should*.

### 10.1 Hard filters (all must pass)

1. Node status `active` (not `suspect`, `offline`, `quarantined` or `revoked`) and certificate valid.
2. Node supports the task type and the job's `pipeline_version`.
3. LLM context window ≥ the task's estimated input + output tokens × 1.2.
4. `trust_tier` is allowed for the task (§9.5).
5. Region satisfies the job's data-residency constraint, if any.
6. Free slot available (`in_flight < max_concurrency`).
7. Not in **cooldown** (after consecutive failures, see §11) and not excluded for this task (a node that already failed this task isn't retried on it).
8. For `embed`: node's embedding model == the pinned model for this pipeline version.

### 10.2 Score factors

Every factor is normalised to `[0, 1]`, where higher is better. Stats are kept **per node and per task type**, because a node can be good at `extract.skills` and too slow for `segment`.

| Factor | Symbol | How it's measured |
|---|---|---|
| **Reliability** | `R` | Beta-posterior mean of success: `(s + a₀) / (s + f + a₀ + b₀)`, with prior `a₀=2, b₀=1` and time-decayed counts (half-life 24 h). Timeouts and lease expiries count as failures. |
| **Speed** | `S` | Expected duration for *this* task: `d̂ = overhead + tokens / throughput` using EWMA throughput (α = 0.2). `S = d̂_min / d̂`, where `d̂_min` is the fastest eligible node for this task. |
| **Load** | `L` | `1 − in_flight / max_concurrency`, multiplied by `(1 − gpu_or_cpu_util)` from the last heartbeat. |
| **Availability** | `A` | Fraction of expected heartbeats received over the last 24 h × heartbeat regularity (low jitter = 1). |
| **Network** | `N` | `1 / (1 + rtt / rtt_ref)` with `rtt_ref = 100 ms`; penalised further if measured bandwidth is low and the payload is large. |
| **Output quality** | `Q` | Weighted mix of: first-attempt schema-validation pass rate, evidence-check pass rate, and **agreement rate** on spot checks (a sample of tasks is also run on a reference node or the cloud LLM, and outputs are compared field by field). |
| **Capability fit** | `F` | Model tier vs task need (e.g. `segment` and `summarize` prefer `medium`+), context margin, structured-output support. |
| **Cost** | `C` | `1 − cost / cost_max` across eligible nodes; battery-powered nodes get a cost penalty. |
| **Locality** | `D` | 1 if same region as the job's data, decaying with distance tier. |

Penalties and bonuses:

- **Failure penalty** `P`: `0.15` per consecutive failure in the last hour, capped at `0.6`.
- **Exploration bonus** `X`: UCB-style `c · sqrt(ln(T) / (1 + n))`, where `T` is the total assignments of this task type and `n` is this node's assignments. New nodes therefore get tried instead of starving behind veterans. `c = 0.1` by default.

### 10.3 Score

```
score(node, task) = Σ_k  w_k(task_type) · factor_k(node, task)      # k ∈ {R,S,L,A,N,Q,F,C,D}
                  + X(node, task_type)
                  − P(node)
```

The node with the highest score wins. Ties are broken at random. To avoid always hammering the top node, an optional **softmax sampling** mode picks a node with probability `∝ exp(score / τ)` (τ = 0.05 by default ≈ near-greedy).

Fairness cap: no node gets more than `MAX_SHARE` (default 50 %) of the tasks for a single job, so one node failing doesn't stall a whole job.

### 10.4 Weights per task class

Weights are configurable (YAML). Defaults:

| Factor | `ingest` (file transfer + CPU) | `segment` (critical path) | `extract.*` (parallel bulk) | `link_skills` | `summarize.*` (quality) | `embed` (throughput) |
|---|---|---|---|---|---|---|
| R reliability | 0.25 | 0.25 | 0.20 | 0.20 | 0.15 | 0.20 |
| S speed | 0.20 | 0.25 | 0.15 | 0.15 | 0.10 | 0.25 |
| L load | 0.15 | 0.10 | 0.20 | 0.10 | 0.10 | 0.20 |
| A availability | 0.10 | 0.10 | 0.05 | 0.05 | 0.05 | 0.05 |
| N network | 0.15 | 0.05 | 0.05 | 0.05 | 0.05 | 0.10 |
| Q quality | 0.10 | 0.15 | 0.20 | 0.25 | 0.35 | 0.05 |
| F fit | 0.05 | 0.10 | 0.05 | 0.15 | 0.15 | 0.05 |
| C cost | 0.00 | 0.00 | 0.05 | 0.05 | 0.05 | 0.05 |
| D locality | 0.00 | 0.00 | 0.05 | 0.00 | 0.00 | 0.05 |

### 10.5 How stats are updated

- **After every attempt:** success/failure/timeout, duration, tokens in/out, validation result, evidence-check result → `NodeStats` (EWMAs + decayed counters).
- **After every heartbeat:** load, utilisation, RTT, availability.
- **After spot checks:** agreement rate. `SPOT_CHECK_RATE` defaults to 5 % for `standard` and 100 % for `probation`.
- Stats are cached in the scheduler's memory and written to Postgres every few seconds, so scoring never queries the database per task.

### 10.6 Node lifecycle by QoS

```
probation ──(PROBATION_TASKS done, Q ≥ 0.8)──▶ standard
    │                                               │
    └──(Q < 0.5 or bad signature)──▶ quarantined ◀──┘ (agreement < threshold, evidence failures)
```

Promotion to `trusted` is always a manual admin decision; QoS alone never grants access to PII.

## 11. Fault tolerance

| Failure | Handling |
|---|---|
| Node dies mid-task | Its liveness lease (3 heartbeat intervals, renewed by each heartbeat) expires → task back to `ready`, attempt recorded as `timeout`. A separate execution deadline (3 × expected duration, min 60 s) catches nodes that keep sending heartbeats but are stuck. |
| Invalid output (schema, ranges, evidence) | Attempt marked `invalid`, counted against node `Q`. Task retried on a **different** node. |
| Straggler | If a task runs past the p95 duration for its type, a **hedged copy** is launched on another node. The first valid result wins and the other is cancelled. Limited to critical-path tasks by default. |
| Repeated failure | After `MAX_ATTEMPTS` (default 3) on fog nodes, the task is sent to the **fallback executor**: the cloud LLM, i.e. single-mode behaviour. |
| Fallback also fails | Task `dead`. For `extract.*` the job continues with that section marked `extraction_failed` (the raw text is kept in `other`). For `segment` the job falls back to the **`one_shot` profile**. |
| A job can't finish for a reason on our side | **The student never hears of it.** A job is `failed` only when the document itself is the problem (not a CV, malicious, unreadable, too long) or its file was lost. Anything else (a dead step, a passed deadline, the scanner or a model down, a bug) is retried: the dead steps run again after a growing wait (5, 10, 20, 40, 60 min), and after `JOB_SYSTEM_RETRIES` (5) the job is parked as `stalled` and logged as an error, with nothing deleted. `GET /admin/jobs?status=stalled` lists them; `POST /admin/jobs/{id}/retry` resumes one. Meanwhile the site shows "taking longer than usual". |
| No worker available | In fog mode with no laptop connected, job deadlines stop counting and never fire: a CV waiting for a laptop is not late. |
| Node misbehaving | From the 2nd consecutive failure (`k ≥ 2`) → cooldown `min(30 s · 2^(k−2), 30 min)`. Thresholds in §10.6 → quarantine. |
| Orchestrator restart | All state is in Postgres. On boot: expired leases are reclaimed, and the DAG engine resumes every `running` job from its stored task outputs. |
| Duplicate results | The first valid result for `(task_id)` is committed with a conditional update; later ones are ignored (but still scored). |

The fallback chain shows why this is a *substitute*: in the worst case the job degrades gracefully into exactly what a single cloud LLM would have done.

## 12. Single mode in detail

`MODE=single` runs one process (`resume-extractor serve`) with:

- the public API,
- the DAG engine and the deterministic stages,
- a `LocalExecutor` that runs LLM tasks as asyncio tasks with a concurrency limit (`LOCAL_CONCURRENCY`, default 4),
- one `LLMClient` pointed at a cloud LLM and one `Embedder` (cloud or in-process).

What's **disabled**: node registry, enrollment, mTLS, scheduler, QoS, redaction (no third parties involved), hedging. What's **unchanged**: schemas, prompts, the DAG, merge, skill normalisation, evidence checks, persistence, API.

Profiles in single mode:

| Profile | Behaviour | Use |
|---|---|---|
| `staged` (default) | Same DAG as fog: segment → parallel extract → merge → … | Production on a single server. Usually better quality than one-shot, since prompts are smaller. |
| `one_shot` | One structured call for the whole `CandidateProfile` (minus summaries), then the normal link → summarize → embed → persist. | Baseline for evaluation; fallback when `segment` fails. |

The `LLMClient` interface is deliberately small so any provider fits:

```python
class LLMClient(Protocol):
    async def structured(self, *, system: str, user: str,
                         schema: type[BaseModel], max_output_tokens: int) -> LLMResult: ...
    # LLMResult = parsed model + input/output token counts + model id + latency

class Embedder(Protocol):
    model_id: str
    dim: int
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
```

Two adapters come first:

- **OpenAI-compatible HTTP client.** One client covers OpenAI, Groq, Together, vLLM, Ollama and llama.cpp server, so it serves both the cloud LLM in single mode and local models on nodes.
- **Ollama native client** (`/api/generate` and `/api/embed`), the setup proven in talent-matcher: JSON-schema `format`, `think: false` for Qwen3, temperature 0, explicit `num_ctx`/`num_predict`. `done_reason == "length"` is treated as **truncation**, never as a valid answer. The handler retries on smaller overlapping fragments where that makes sense (`one_shot`, long sections), and otherwise reports `fail` `output_truncated`.

Other providers are added as extra adapters behind the same protocol.

## 13. APIs

### Public (clients, the pyfac site)

| Method | Path | Description |
|---|---|---|
| `POST` | `/v1/jobs` | Multipart upload of a CV (+ optional `priority`, `region`, `callback_url`). Returns `202 {job_id}`. |
| `GET` | `/v1/jobs/{id}` | Status, per-stage progress, timings. |
| `GET` | `/v1/jobs/{id}/result` | The `CandidateProfile` (404 until `completed`). |
| `DELETE` | `/v1/jobs/{id}` | Cancel a running job, or erase a completed job's data (GDPR erasure). |
| `POST` | `/v1/search/skills` | (later) Vector search over skills/summaries. |

Authenticated with an API key (header) for server-to-server use.

### Data API for other teams (`pyfac-data-api`, `data_api/app.py`)

Other teams (the innovation team, for one) read the reviewed resumes with keys made and revoked in the admin app
(*API keys*), each with scopes; every call is logged per key in `api_key_uses`.

| Method | Path | Scope | What it returns |
|---|---|---|---|
| `GET` | `/v1/resumes` | `profiles` | Each student's latest reviewed resume, oldest first, paged (`since`, `cursor`, `limit`). |
| `GET` | `/v1/resumes/search?q=` | `profiles` | Students whose name or email matches `q`. |
| `GET` | `/v1/resumes/{job_id}` | `profiles` | One reviewed resume. |
| `GET` | `/v1/resumes/{job_id}/file` | `files` | Its original PDF or DOCX. |
| `POST` | `/v1/match` | `match` | Every student ranked against a query in plain language (below). |
| `GET` | `/v1/resumes/{job_id}/relevant` | `relevant` | The sponsors and offers closest to that student, with scores (below). |
| `POST` | `/v1/relevant` | `relevant` | The same for a resume of your own, as text or JSON (below). |
| `POST` | `/v1/match/job` | `match` | Every student ranked against a posting of your own, as text or JSON (below). |
| `POST` | `/v1/similar` | `similar` | How similar two things are: texts, resumes, postings, offers, sponsors (below). |

`POST /v1/match` with `{"query": "flutter and firebase engineering students", "limit": 20, "offset": 0}` (query at
most 600 characters, limit 1–50) answers `{"understood", "count", "results": [{job_id, student_id, score,
matched_skills}]}`; each result also carries its `profile` (and `completed_at`) only when the key has `profiles` too.

`GET /v1/resumes/{job_id}/relevant?limit=10` (1–50 of each; `job_id` the student's latest reviewed resume, else 404)
answers `{"job_id", "student_id", "sponsors": [{sponsor_id, name, tier, logo_url, website, score, matched_skills}],
"offers": [{offer_id, title, organization, sponsor_id, sponsor, ref, role, contract, location, remote, duration,
summary, score, matched_skills, must_have_met}]}`, closest first. A sponsor scores the closeness its pool is drawn by
(its admin-only description's cosine with the candidate vector; with key skills `0.7 × cosine + 0.3 × their share`),
only this edition's published sponsors with a description count, and the description never comes back. An offer (read
from a PFE book or posting, `core/offers.py`) scores `0.7 × cosine + 0.3 × coverage` of what it asks for (must-haves
1, nice-to-haves ½), the skills alone when it has no comparable vector. No model call: 2000 calls an hour per key.

**Your own posting or resume** (`retrieval/custom.py`). `POST /v1/match/job` takes `{"text": a posting}` or
`{"job": {"title", "summary", "must", "nice", "topics"}}` and answers as `/v1/match`; a text is read with the prompt
that reads PFE books' offers (`core/prompts/offer_extract.md`), keeping only requirements whose quote is in it
(`core/offer_check.py`). `POST /v1/relevant` takes `{"text": a resume}` or `{"resume": {"headline", "summary",
"skills"}}` and answers as the `GET` above; a text is read into a headline, a summary and skills
(`retrieval/prompts/resume_gist.md`), each skill kept only if its quote is in it. Up to 12,000 characters. Each text is
read once, ever (cached in `search_intents` by wording, model and prompt); new texts read are limited to 30 an hour per
key (429), and without a model they are refused (503) while JSON still works.

**Similarity.** `POST /v1/similar` with `{"a": …, "b": …}`, each exactly one of `{"text"}` (embedded, not read),
`{"resume"}`, `{"job"}`, `{"job_id"}`, `{"offer_id"}` or `{"sponsor_id"}`, answers `{score, cosine, skill_cover,
shared_skills, a, b}`: the cosine, or when one is a resume and the other asks for skills (a posting, an offer, a
sponsor's key skills) `0.7 × cosine + 0.3 × coverage`; two resumes name the skills they share. 409 if the two were
embedded by different models.

- **How it ranks:** the model reads the query once per wording into structured requirements (`retrieval/intent.py`,
  cached for good; `understood` says how): `must_have` and `nice_to_have` skills, `locations`, `statuses`, `schools`,
  `topics` and `names`. Every student with a reviewed resume is scored by
  `0.7 × cosine(query, candidate vector) + 0.3 × skill coverage`, where a must-have counts 1 and a nice-to-have ½ (just
  the cosine when the query names no skill; skills are matched by ESCO concept or any of its names,
  `retrieval/skills.py`). Statuses, schools and locations filter; topics and names weigh only through the embedding.
  Without the model (or past its budget), skills the query names in the ontology's words ("ML", "apprentissage
  automatique") are still read as must-haves. No sponsor pool, no model call per student.
- **Where:** the data API checks the key, logs the call and limits it (`MATCH_PER_HOUR`, 120 an hour per key), then
  forwards it to `pyfac-retrieval`'s internal `/internal/match` (`MATCH_URL`, `MATCH_SECRET`), which holds every
  student's vector in memory. So teams keep one base URL, and the keys stay in one place. Without `MATCH_URL` the
  route answers 404.

### pyfac site integration (`/api/resumes/me`)

Students add their resume and follow its review on the site's `/dashboard` page (`pyfac/app/dashboard/page.tsx`, `pyfac/components/site/ResumePortal.tsx`: Received → In review → Done, or the failure in plain words), which calls `pyfac/app/api/resumes/me/route.ts`. `RESUME_UPLOADS_ENABLED=false` on the site closes uploads. The arrangement doesn't put the orchestrator in the upload path at all (spec 01 §16.0, §17.2):

| Method | Path | What the site does |
|---|---|---|
| `PUT` | `/api/resumes/me` | Check size and type, upload to Blob `quarantine`, enqueue `submit`, then `erase` for the user's previous job, if any. Save the user's CV row in the **site's own database** (status `processing`). Returns `200 {status, filename, sizeBytes, updatedAt}`. Errors: `400` invalid or missing file, `409` an upload for this user is already in flight, `413` over 8 MB, `503` if the queue can't be reached. |
| `GET` | `/api/resumes/me` | Reads the site's own row: `200 {status, filename, sizeBytes, updatedAt}`, or `404`. Works even when the orchestrator is down. |
| `DELETE` | `/api/resumes/me` | Enqueues `erase` for the current job and deletes the row. Always `204`. |

- `status` is `"processing" | "ready" | "failed"`. The orchestrator pushes it with **signed status webhooks** (`processing` when picked up, `ready`, or `failed` + `error_code`) to a site callback endpoint, which updates the row. Webhooks that can't be delivered are retried from an outbox.
- **One CV per user;** the in-flight lock (`409`) and the file name live on the site side. The orchestrator only knows an opaque `client_ref` (the user id) and never sees file names.
- **Credentials:** shared keys stay disabled on the storage account. The site authenticates as its own Entra ID app, which can only *create* files in `quarantine` and *send* messages to the queue. It can't read CVs, list or delete files, or consume messages (`infra/setup-storage.*`).
- The site's own database can be serverless (Neon). It's written once per upload and once per status change, and it's never polled by the orchestrator.
- **Implemented** in `pyfac/`: `app/api/resumes/me/route.ts` (upload/status/delete), `app/api/resumes/callback/route.ts` (signed status webhooks), `lib/resumes/*`, tables `pyfac.resumes` + `pyfac.resume_uploads` (migration `drizzle/content/0002_resumes.sql`).
- Rate limits (5 uploads per hour, 20 per day per user) stay in front of the site's upload route.

### Node API (gRPC)

Laptops talk to the orchestrator over **gRPC** (decided 2026-10-12, replacing WebSockets). The contract is [`proto/node_gateway.proto`](proto/node_gateway.proto); details are in spec 01 §12.

| Port | Call | What it does |
|---|---|---|
| 8444 (TLS) | `Enrollment.Enroll` | Token + CSR → certificate. The only call without a client certificate. |
| 8443 (mutual TLS) | `NodeGateway.Session` | One long-lived **bidirectional stream** per laptop: `Hello`, heartbeats, acks, results and failures go up; `Welcome`, assignments, cancellations, pings and drain come down. |
| 8443 | `NodeGateway.FetchSource` | Streams the scanned CV file to the laptop holding an `ingest` attempt. |
| 8443 | `NodeGateway.Renew` | New certificate before the current one expires. |

Why gRPC rather than WebSockets or a broker: a typed contract with generated code instead of a hand-written protocol, built-in keepalives and deadlines, and **mutual TLS handled by the gRPC server itself** (no proxy). A broker such as MQTT would be one more server to secure, and brokers are built for "first consumer wins" while our scheduler picks the node.

### Admin

`POST /admin/enrollment-tokens`, `GET /admin/nodes`, `GET /admin/nodes/{id}/stats`, `POST /admin/nodes/{id}/revoke`, `POST /admin/nodes/{id}/promote`, `PUT /admin/qos/weights`.

### Optional export in TalentMatch's format

**Our own profile is the contract:** `GET /v1/jobs/{id}/result` returns the whole `CandidateProfile` (activities included), and the vectors are in Postgres (`embeddings`). TalentMatch (`../talent-matcher`) was an inspiration, not a requirement: nothing here is shaped to fit it.

For anyone who wants to run TalentMatch's later phases on our output, an export converts a profile into its file formats. Its phase 3 (ESCO graph) reads a **Phase 1 document** JSON (`full_text`, per-page records, `sha256` as `document_id`, `resume_verification`) and a **Phase 2 profile** JSON (claims as `entities` and `relations`, each with evidence `{quote, start, end}` as character offsets into `full_text`). Phases 5–6 (matching, evaluation) read the graph that phase 3 builds.

`GET /v1/jobs/{id}/export/talentmatch` returns `{"phase1": …, "phase2": …}` in exactly those schemas:

- `full_text` is our numbered text with the `Lnnn: ` prefixes removed, and every evidence offset is computed against that string. TalentMatch re-checks every quote against `full_text`, so the two must agree exactly.
- Page `regions` are empty (we don't keep bounding boxes), and `extraction_method`, `ocr_confidence`, `needs_ocr` and warnings are filled from `ExtractTextOutput.pages`.
- `resume_verification` is built from our `ResumeGate`.
- Our ESCO links (always computed) are included, so TalentMatch's phase 3 can reuse them instead of re-linking.
- The export only carries what TalentMatch's format has room for: activities (clubs, competitions, training…) and the vectors are not in it (the skills found in activities are, as ordinary skills). Use our own profile for everything.

A batch form, `talentmatch-export <job ids…> --out <dir>`, writes the files into TalentMatch's `data/output/phase1` and `phase2` folders, so `main.py --phase 3` and the later phases run unchanged.

## 14. Storage

| What | Where |
|---|---|
| Jobs, tasks, attempts, nodes, stats | Postgres, schema `resume_extractor` |
| Task inputs/outputs (JSON) | Postgres `JSONB` (small) |
| Final profiles | Postgres `JSONB` + normalised tables for skills/experiences (for SQL filtering) |
| Embeddings | `pgvector` columns with an HNSW index, one table per vector kind |
| Original CV files | Blob storage behind an interface: local disk (dev), Azure Blob in production (`quarantine` and `clean` containers; the existing `infra/setup-storage.*` scripts are extended for this) |
| Submission inbox | Azure Storage Queue `resume-submissions` (+ `resume-submissions-poison`) |
| Per-user CV record (current job, file name, status) | The **pyfac site's** database, not ours |

Retention: the original file is kept indefinitely (`KEEP_SOURCE_FILES`, the default); the extracted text and task payloads are deleted after `RAW_RETENTION_DAYS` (default 30). The final profile, and the file, are kept until erased (the student's deletion, through the queue or the API).

This is a **separate Postgres database** from the pyfac site's (Neon) database. The two systems share no tables. Ours runs as a normal, always-on Postgres container on the orchestrator VM, **not serverless**: the orchestrator writes heartbeats, leases and stats every few seconds, and relies on `LISTEN/NOTIFY` and session locks.

## 15. Docker and local setup

Images:

| Image | Contents |
|---|---|
| `resume-extractor-orchestrator` | API, DAG engine, scheduler, in-process CA, local executor (with Tesseract, for single mode). Built from [`orchestrator/Dockerfile`](orchestrator/Dockerfile) |
| `resume-node-llm` | Laptop LLM worker: node agent + handlers + document toolchain (PyMuPDF, python-docx, Tesseract). [`node/Dockerfile`](node/Dockerfile) |
| `resume-node-embed` | Laptop embedding worker: node agent + handlers, no OCR. [`node/Dockerfile.embed`](node/Dockerfile.embed). Both run with [`node/docker-compose.yml`](node/docker-compose.yml) on each laptop (§8.4) |
| `pgvector/pgvector:pg17` | Database |
| `clamav/clamav` | Malware scanner (`clamd` + `freshclam`) next to the orchestrator, on the internal network only, in both modes |
| `ollama/ollama` (optional sidecar) | Local LLM for nodes |

Compose files:

- **[`docker-compose.yml`](docker-compose.yml)** (the server): `orchestrator` + `postgres` + `clamav`. `MODE=single` makes the orchestrator run every task itself (Ollama at `OLLAMA_URL`, or any OpenAI-compatible API with `LLM_BACKEND=openai`); `MODE=fog` sends them to laptops, which need ports 8443 and 8444. Settings go in `.env` ([`.env.example`](.env.example)). The file's header lists the first-run steps: services, ontology import and index, then the orchestrator.
- **[`node/docker-compose.yml`](node/docker-compose.yml)** (one per laptop): the LLM worker and/or the embedding worker, each with its own Ollama (§8.4).
- **[`docker-compose.dev.yml`](docker-compose.dev.yml)** (development): only Postgres (port 55432) and ClamAV (53310), for running the orchestrator and tests from the venv.

Heterogeneous fleets for QoS experiments run on one machine with `python -m bench.stack --mode fog --docker --nodes "fast:" "slow:--simulate-latency-ms=8000" "flaky:--simulate-failure-rate=0.3"`: each node is its own container with its own identity, enrolled through the admin API. `python -m bench.suite` runs the benchmark configurations one after another.

### Production deployment

```
 pyfac site (Next.js + Neon) ─Entra─▶ Azure Storage: Blob [quarantine | clean] + Queue [resume-submissions]
          ▲                                       ▲   │
          │ signed status webhooks                │   │ drain (2 s)
          │                                       │   ▼
 ┌────────┴──────────── Azure B2s VM (docker compose, always on) ──────────────┐
 │  caddy (HTTPS API) · orchestrator (+ gRPC 8443/8444) · postgres · clamav     │
 └───────────────────────────────────▲─────────────────────────────────────────┘
                                     │ outbound gRPC stream (mutual TLS)
                          teammates' laptops (nodes)
```

- **One VM** (Azure B2s, 2 vCPU / 4 GB, ≈ $30/month): ClamAV ≈ 1–1.5 GB, Postgres and the orchestrator fit beside it. Back up the Postgres volume (nightly `pg_dump` to Blob).
- **No serverless pieces in the orchestrator's path.** The site's database (Neon) only records CV status per user.
- **Outage behaviour:** if the VM is down, uploads still succeed and wait in the queue. Jobs that were running resume from Postgres when it comes back (spec 01 §8.5), and status webhooks are retried from the outbox.

## 16. Observability

- **Structured logs** (JSON) with `job_id`, `task_id`, `node_id`, `attempt` on every line.
- **Prometheus metrics**: jobs by status, stage duration histograms, task attempts by outcome, per-node score components, queue depth, lease expiries, fallback rate, LLM tokens in/out.
- **OpenTelemetry traces**: one trace per job, one span per task attempt, spans propagated to nodes.
- `GET /admin/nodes/{id}/stats` returns each node's current score breakdown, so it's always possible to answer "why did node X get this task?".

## 17. Evaluation: proving it substitutes a single LLM

The project's claim is that the fog pipeline can replace one big LLM. That needs to be measured, not assumed.

- **Test set:** 50–100 CVs (anonymised or synthetic), mixed languages (EN/FR/AR) and layouts, each with a hand-labelled `CandidateProfile`.
- **Systems compared:**
  1. `single/one_shot`, the reference "one cloud LLM",
  2. `single/staged`,
  3. `fog` with local models only,
  4. `fog` with cloud fallback.
- **Metrics:**
  - field-level precision/recall/F1 per matter (dates, titles, companies…),
  - skills: recall of labelled skills, precision (hallucinated skills), evidence validity,
  - summary faithfulness (LLM-as-judge against the structured profile + spot human review),
  - end-to-end latency (p50/p95), cost per CV, % of tasks that needed fallback,
  - robustness: results with 0, 1 and 2 of 3 nodes killed mid-run.
- A script `eval/run.py` will produce a comparison table for the report.

### Results so far (2026-10-13)

Full tables in [`bench/results/REPORT.md`](bench/results/REPORT.md) (regenerate with `python -m bench.report`). Twelve real CVs from the PYFAC collection (one scanned), qwen3:4b on one laptop GPU (RTX 3050 Ti, 4 GB). There are no hand labels yet, so quality is measured with proxies (skills found, evidence kept, ESCO links), not F1.

| What was measured | Result |
|---|---|
| **Cost of distributing** (same GPU, 1 Docker node vs the orchestrator alone) | 9.3 CV/h in fog vs 9.5 and 10.0 CV/h in two single-mode runs: within run-to-run noise (±5 %). Same model work per CV (≈ 18.5 calls, 29.5k tokens in, 4.6k out) and the same output. Containers, gRPC, mutual TLS and signatures cost nothing measurable next to the model. |
| **Staged vs one big call** (the "single LLM" this replaces) | With a 4B model, one call per CV failed on 3 of the 7 CVs it finished (2 unusable outputs after retries, 1 past the job deadline), found ≈ 9 skills per CV vs ≈ 40, and was slower (7.5 vs 9.5 CV/h): long prompts need the 8k–16k context, which spills off a 4 GB GPU. Staged completed 12/12 every time. *Partial run: the laptop slept after 59 min.* |
| **Resilience** (3 Docker nodes: normal, +8 s per task, 30 % injected failures) | 11/12 completed with 37 failed and 6 timed-out attempts absorbed by retries on other nodes. The one loss was a 30-minute job deadline. Three nodes sharing one GPU made Ollama reload the model between context sizes, which separate laptops don't do. The deadline is now 60 min. |
| **Scaling** (model calls simulated at 1.5 s, everything else real) | 1 → 2 → 4 → 8 nodes: 2.00×, 3.97×, 7.58× (95 % efficiency at 8). Before the laptop slept, per-task orchestration overhead measured 25–35 ms p50. |
| **Where the time goes** | ESCO validation is ≈ 60 % of input tokens (≈ 8.5 small calls per CV). Sizing those batches to the 4k context took them from 230–540 s to 15–50 s each; the next gain is shorter candidate descriptions. |

Found and fixed by these runs: a reconnect race that failed fresh attempts as lost, a lone node excluded forever after one failure, exec deadlines that ignored the node's queue, link batches that forced a 16k context, skills lists that overflowed their output cap, and `profile=one_shot` being ignored.

**What those numbers missed.** A demo on a fictional CV then showed that every summary was its own prompt instruction and that an internship had been merged into the next job. The benchmarks counted jobs and skills, so neither showed. The summary and job numbers above predate the fixes. Since then:

- **[`core/quality.py`](core/quality.py)** runs mechanical checks on every finished profile, comparing strings only:
  - a summary that repeats its instructions, copies the profile, or is missing;
  - an experience summary that doesn't write an employer's name as the profile does;
  - a bullet in both responsibilities and achievements, the same job or language twice;
  - a skill equal to the headline or a job title, a language name that isn't English;
  - a company not in the CV's experience lines;
  - a skills-list skill named in an entry's lines but not listed for it.

  Judgements (is this phrase a skill, is a bullet a measured result, is a job missing, is a summary faithful) are the LLM reviewer's (stage 5b). `bench.run` reports the number of profiles with issues for every configuration.
- **[`bench/golden.py`](bench/golden.py)** runs fictional CVs ([`eval/fixtures/`](eval/fixtures/), built by `python -m eval.fixtures.make_fixtures`) through the real pipeline and checks each against its `.expect.json`: contact, every job, degree, project and language, required skills, and skill years within bounds. It writes `examples/<name>.source.txt` and `examples/<name>.profile.json` so a run can be read side by side. Run `python -m bench.golden` after any prompt or pipeline change; it exits 1 on a failure.
- **The model extracts; code validates, parses and reports (rule since 2026-10-13).** Code never writes or reclassifies content. An audit removed every place where it did: a composed activity summary, regexes that moved bullets between responsibilities and achievements, a headline guessed from the header, a job-title regex that dropped skills, skills credited to jobs by text matching, months patched in from the text, a country table and a French-name language table.

  Those judgements are now fields the model fills (`headline`, city/region/country, ISO language `code`, a required `skills` list per entry) or clearer rules in the prompts. The old heuristics survive only as checks in `core/quality.py`, so a model failure fails the golden check instead of being hidden.

  What code still does:
  - **Reject:** quotes and bullets not found in the CV, review issues whose quotes aren't real or show no difference, summaries that repeat their instructions or copy their input, ESCO links whose labels don't cover a competency's words, and skills that equal the headline or a job title the model gave.
  - **Ask again:** the split self-check, an entry-count retry when a part shows more date ranges than entries, a name the model didn't copy as written (quoted back to it), and a summary that doesn't write an employer's name as the profile does.
  - **Parse what the model copied:** dates, CEFR grades in the model's level string, ISO code to English name.
  - **Clean the extracted text:** ligatures; a blank string the model wrote for "none" is stored as null.

- **Spread parts and one prompt per matter (2026-10-13).** The split labels lines instead of returning section starts (stage 1b), a part may come from several places in the CV, and each matter has its own extraction prompt. A third fixture, `fictional_backend_spread_en`, covers a job cut by a page break with a running header, an "INTERNSHIPS" section and a second skills list.

  The audit also found the extraction prompt's preamble ("keep wording close to the original, do not summarise") being prepended to the summariser, contradictory date and evidence rules inside it, an unused gate prompt, and a gate confidence the one-shot path invented (0.9).

### The model (2026-10-14)

- **`qwen3:4b` is a thinking-only model.** Ollama's `qwen3:4b` tag is now Qwen3-4B-Thinking-2507. It has no non-thinking mode: its template always opens `<think>`, and `think: false` left that block open, so every structured answer was written inside an unfinished thought. Its first-choice tokens were "Hmm" and "We", and it broke names while copying them ("Dataly: SARL" for "Datalyse SARL", "d'Ing: Tunis" for "d'Ingénieurs de Tunis"; the logprobs show the model, not the grammar, choosing the ":"). The Ollama client now detects such a template and prefills the answer with an empty, closed think block, which is how Qwen3's own non-thinking mode works (`OllamaClient.closes_think`). That fixed both names, and the split eval went to 3/3 fixtures on the first attempt.
- **`gemma3:4b` was worse at the split** (0/3 fixtures: it numbered lines from 0 and drifted). It was not tried on the extraction tasks.
- **To try next:** `qwen3:4b-instruct` (Qwen3-4B-Instruct-2507, ≈ 2.5 GB), the non-thinking sibling the pipeline was designed for. It is not pulled yet.
- Split-only tuning: `python -m bench.split_eval [--prompt a.md b.md] [--model m1 m2]` runs the real split on the fixtures, one call per window.

### Objective benchmarks: hand labels and relevance grades (2026-10-20)

The proxies above (skills found, the LLM reviewer, `core/quality.py`) say where to look; they don't say how often
the system is right. Two benchmarks do, measured against people's judgement. Per-CV files are real personal data
and stay in `eval/dataset/` (gitignored); only aggregates go to `bench/results/`.

**Extraction accuracy** ([`bench/accuracy.py`](bench/accuracy.py), [`bench/label.py`](bench/label.py)):

```bash
python -m bench.accuracy snapshot --run qwen3-4b [--since 2026-10-15T05:00]   # keep a run's profiles, one per CV file
python -m bench.label --run qwen3-4b --who <name>                             # label in the browser (127.0.0.1:8765)
python -m bench.accuracy report                                               # every run against the finished labels
```

- A label is what the CV says: contact (name, email, phone, LinkedIn, GitHub), each job (company, title, start,
  end), degree (institution, degree, field, start, end) and project (name, start, end), and the skills the CV names.
  The page shows the CV (file and text) beside a form pre-filled from a run's profile; every value is a guess to
  check. Tunisian CVs come first. Aim for 20–30 finished labels.
- Scoring: precision, recall and F1 per field and per matter, micro-averaged. Strings compare without case, accents
  or punctuation; dates at the label's precision ("2023" matches any month of 2023); entries are paired to
  maximise their total similarity, dates included, so two internships with the same title are told apart. Skills
  count by name or alias; only skills the profile says are named in the CV are scored.
- Comparing models: run the same CVs with each model (qwen3:4b, the cloud model, qwen3:4b-instruct), take a
  snapshot of each run (`--since`/`--until` around it), and report them side by side.
- Bias to keep in mind: labels start from one run's profile, so a labeller who accepts a value too quickly favours
  that run. Pre-fill from the run you trust least, or alternate.

**Retrieval relevance** ([`bench/retrieval.py`](bench/retrieval.py), items in
[`bench/retrieval_set.json`](bench/retrieval_set.json)):

```bash
python -m bench.retrieval rank                    # 22 searches + 4 sponsor descriptions, over a local copy (recruit_dev)
python -m bench.retrieval grade --who <name>      # blind 0–3 grades in the browser (127.0.0.1:8766)
python -m bench.retrieval report
```

- Rankers: `keyword` (the site's search without the model), `cosine` (embedding only: pools without key skills),
  `hybrid` (0.7 × cosine + 0.3 × skill coverage: pools with key skills, searches with read skills), `model` (the
  site's search before 2026-10-20: the reading as given, ordered skills, then topics, then names, then cosine), and
  `fused` (the site's search now, [`retrieval/ranking.py`](retrieval/ranking.py)): the reading settled against the
  students (a must-have nobody has is shown back to the model once, then searched as a topic), skills scored by where
  they are written (skills list 3, title 2, text 1), and Reciprocal Rank Fusion of skills, BM25 over the profile,
  the profile's vector and its best entry vector, students with more must-haves always first. `bm25` and `entries`
  are single channels, for diagnosis. Each ranker's top 10 are pooled and shown shuffled, without names or the
  ranker; the site and the bench call the same functions.
- Report: our own metrics, then ranx (`pip install -e ".[bench]"`): nDCG@10, P@10 and recall@20 with a paired
  Student's t-test between rankers.
- Grades: 3 exactly what was asked, 2 relevant, 1 marginal, 0 not. Reported per ranker: nDCG@10, P@10 and recall@20
  (2–3 relevant), and between graders, exact agreement and quadratic-weighted Cohen's kappa. Two graders on the same
  items make the numbers trustworthy; one grader's numbers are an opinion.

Status: both run end to end. The committed reports hold **demo** labels and grades (`claude-demo`, flagged in the
report), only to show the tooling works; the team's labels replace them. On three demo-labelled Tunisian CVs,
qwen3:4b found every job and project but got dates right 52 % of the time (bare years for months, honours inside
degree names) and 43 % of its named skills were real skills of the CV (an email address, a street address, job
tasks): a small sample, but the weak spots the team labels should confirm or refute.

## 18. Folder layout

```text
resume_extractor/
├── README.md                     ← this file
├── specs/                        # technical specifications, one per component
├── proto/                        # node_gateway.proto: the gRPC contract between orchestrator and laptops
├── pyproject.toml
├── core/                         # shared by orchestrator, nodes and single mode
│   ├── schemas/                  # Pydantic models: profile, matters, skills, tasks
│   ├── prompts/                  # one prompt file per task type, versioned
│   ├── handlers/                 # ingest.py, segment.py, extract.py, link.py, summarize.py, embed.py
│   ├── evidence.py               # literal evidence matching, label normalisation (implemented)
│   ├── dag.py                    # pipeline definition (stages, dependencies, fan-out rules)
│   ├── merge.py                  # deterministic merge + skill facts computation
│   ├── validate.py               # schema, ranges, evidence checks
│   ├── redact.py                 # PII placeholders in/out
│   ├── text/                     # pdf/docx/ocr → line-numbered text
│   └── llm/                      # LLMClient + Embedder protocols and adapters
├── orchestrator/
│   ├── api/                      # public, node and admin routers
│   ├── engine.py                 # DAG engine, job state machine
│   ├── scheduler.py              # matching loop, hedging
│   ├── qos.py                    # stats, scoring, lifecycle
│   ├── registry.py               # nodes, enrollment, revocation
│   ├── pki.py                    # CA interaction, signing
│   ├── executors/                # local.py (single + fallback), fog.py
│   ├── storage/                  # db (SQLAlchemy/asyncpg), blobs, vectors
│   └── migrations/
├── node/
│   ├── agent.py                  # enroll, connect, heartbeat, run, sign, report
│   └── simulate.py               # latency/failure injection for demos
├── docker/
│   ├── orchestrator.Dockerfile
│   └── node.Dockerfile
├── docker-compose.single.yml
├── docker-compose.fog.yml
├── config/
│   ├── qos_weights.yaml
│   └── example.env
├── data/ontology/                # ESCO archives (gitignored) + local IT vocabulary, see its README
├── eval/
│   ├── dataset/                  # (gitignored) CVs + labels
│   └── run.py
└── tests/
```

## 19. Configuration reference

| Variable | Default | Mode | Meaning |
|---|---|---|---|
| `MODE` | `single` | both | `single` or `fog` |
| `SINGLE_PROFILE` | `staged` | single | `staged` or `one_shot` |
| `DATABASE_URL` | — | both | Postgres URL |
| `BLOB_BACKEND` / `BLOB_URI` | `local` / `./data/blobs` | both | `local`, `s3`, `azure` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | — | single, fallback, proxy nodes | Cloud LLM (OpenAI-compatible) |
| `EMBED_BACKEND`, `EMBED_BASE_URL`, `EMBED_API_KEY` | same as the LLM | orchestrator | Where embeddings come from, independently of the LLM: `ollama` (at `OLLAMA_URL`) keeps our own model next to an API LLM; `openai` uses an OpenAI-compatible embeddings endpoint (URL and key default to the LLM's) |
| `EMBED_MODEL`, `EMBED_DIM` | `qwen3-embedding:0.6b`, `256` | both | Pinned embedding model; the defaults are the model talent-matcher validated for ESCO retrieval (en + fr) |
| `LOCAL_CONCURRENCY` | `4` | single | Parallel LLM calls |
| `MAX_ATTEMPTS` | `3` | fog | Fog attempts before fallback |
| `LEASE_TTL_MIN_S` | `30` | fog | Minimum lease |
| `HEARTBEAT_INTERVAL_S` | `10` | fog | Node heartbeat period |
| `SPOT_CHECK_RATE` | `0.05` | fog | Fraction of tasks cross-checked |
| `PROBATION_TASKS` | `50` | fog | Tasks before leaving probation |
| `MAX_SHARE` | `0.5` | fog | Max share of one job per node |
| `QOS_WEIGHTS_FILE` | `config/qos_weights.yaml` | fog | §10.4 table |
| `INFERRED_SKILL_MIN_CONF` | `0.6` | both | Threshold for inferred skills |
| `RAW_RETENTION_DAYS` | `30` | both | Retention of the extracted text and task payloads |
| `KEEP_SOURCE_FILES` | `true` | orchestrator | Keep the original CV file in blob storage indefinitely (until erased); `false` deletes it with the text after `RAW_RETENTION_DAYS` |
| `ENROLLMENT_TOKEN` | — | node | One-time enrollment token (node/docker-compose.yml fills it from `LLM_ENROLLMENT_TOKEN` or `EMBED_ENROLLMENT_TOKEN`) |
| `TASK_TYPES` | all types | node | Task types this node runs; the two laptop images set their own |
| `EMBED_KEEP_ALIVE` | `0` | node + orchestrator | How long Ollama keeps the embedding model loaded after a call (`0` frees the GPU for the LLM; the embedding image, on the CPU, uses `30m`) |
| `INBOX_HOLD_UNTIL_SETTLED` | `false` | orchestrator | Scale to zero: each submission's queue message is held (invisible, renewed) until its job settles, so a queue-length scale rule never stops the app mid-job |
| `CLAMD_WAIT_S` | `240` | orchestrator | How long a scan waits for clamd to finish starting (cold starts) before it counts as a failure |
| `ORCHESTRATOR_URL` | — | node | Where to connect |
| `INBOX_BACKEND` | `azure_queue` | both | `azure_queue` (site submissions) or `none` (direct `POST /v1/jobs` only) |
| `AZURE_STORAGE_ACCOUNT_URL`, `INBOX_QUEUE` | —, `resume-submissions` | both | Blob containers + submission queue |
| `SITE_CALLBACK_URL`, `SITE_CALLBACK_SECRET` | — | both | Signed status webhooks to the pyfac site |

## 20. Build order

Each step is usable on its own, and single mode works before any fog code exists.

1. `core/schemas`, `core/text`, `core/llm` (OpenAI-compatible adapter).
2. Handlers + `dag.py` + `merge.py` + `validate.py`, run end-to-end through `LocalExecutor` from a CLI (`resume-extractor run cv.pdf`).
3. Postgres storage + public API → **single mode complete**.
4. `one_shot` profile + `eval/run.py` → baseline numbers.
5. Node agent + `FogExecutor` with naive round-robin, without auth (local dev only).
6. PKI, enrollment, mTLS, signing, trust tiers, redaction.
7. QoS stats, scoring, hedging, cooldown, quarantine.
8. Fog compose with heterogeneous nodes, observability, full evaluation.

### Status (2026-10-14)

**Built and tested** (124 tests; real-model benchmarks in [`bench/results/`](bench/results/)):

- The whole pipeline in both modes: scan (ClamAV + DOCX/PDF active-content rules) → ingest on a node (text, OCR, LLM split, self-check) → one job per segment → merge **on a node** → ESCO linking → summaries → embeddings → persist.
- Laptop nodes in Docker (§8.4): enrollment, mutual TLS, signed Assigns and Results, certificate renewal, revocation, graceful stop.
- QoS scheduling with hard filters, scoring, cooldown, affinity, hedging (§10.5 of the spec), retries with exclusion and local fallback.
- Azure Storage Queue inbox, signed site webhooks, TalentMatch export, relinking after ontology updates, retention purge.

**Not built yet:**

| Item | Why it can wait |
|---|---|
| Redaction and spot checks for non-trusted nodes (`job_secrets`, agreement scores) | Every node today is a teammate's trusted laptop |
| Wait-for-better, softmax scoring, per-job `MAX_SHARE` fairness | Small fleet; plain best-score works |
| Metrics endpoint and dashboards (§16) | Logs and `/admin/decisions` cover the benchmarks |
| Image signing (cosign), `agent_version` allow-list | Hardening for a wider fleet |

**Deviations from the spec, on purpose:**

- The split labels each line; code derives the sections and entries from the labels, so coverage is always 100 %. Skills are not gathered in the split.
- Plain SQL migrations (`orchestrator/migrations/`) instead of Alembic; in-process events instead of `LISTEN/NOTIFY` (one orchestrator process).
- Merge runs on a node; the exact ontology lookup moved to the internal `link_prepare`, and pgvector retrieval to the internal `link_retrieve`.
- Schema list caps (`max_length`) keep small models from looping on long sections, and a skills *section* returns names only (the name is checked literally in the text, so it is its own evidence); other parts still quote evidence.
- Link validation batches are sized by prompt tokens so every call fits the 4k context (an 8-mention batch needed 16k and took 231 s on a 4 GB GPU).
- Execution deadlines scale with the node's queue, and an excluded node gets a task back when it's the only one that can run it (spec 01 §10.3–10.4).

## 21. Open questions

- **Which cloud LLM** for single mode and fallback? For nodes, `qwen3:4b` + `qwen3-embedding:0.6b` (256 dims) are the proven local baseline from talent-matcher; whether `segment` and `summarize` need a larger model is for the evaluation (§17) to decide. `qwen3:4b` is now the thinking-only 2507 model; the instruct sibling should be compared (§17, "The model").
- **Languages:** English and French are supported end to end (OCR `eng+fra`, bilingual ESCO, French heading rules in the prompts). **Arabic** is not: Tesseract has `ara`, but the reading-order algorithm is left-to-right only. Is Arabic needed?
- **Skill taxonomy:** decided, ESCO 1.2.1 + the local IT vocabulary (stage 5). Unknown tools students list are now proposed and reviewed by models (orchestrator/groups.py, 2026-10-26); still open: who reviews `ambiguous` mentions.
- ~~Where does the orchestrator run?~~ Decided (2026-10-11): one always-on **Azure B2s VM** (2 vCPU, 4 GB, ≈ $30/month, coverable by Azure for Students credit) running the orchestrator, Postgres + pgvector, ClamAV and Caddy (HTTPS for the API) with Docker Compose. Azure Blob + Queue hold files and submissions, so a VM outage loses nothing (§15).
- **Integration with the pyfac site:** does the Next.js app upload CVs directly, and does it need results by webhook or polling?
- **Data retention / consent** wording for candidates submitting CVs.

## 22. What was kept from the old prototypes

### From the removed folders

`resume_parser/`, `resume_service/` and `extractor-demo/` were removed. These parts were carried over:

| Kept as | From | Notes |
|---|---|---|
| `core/schemas/` (metadata, experience, education, certification, language) | `resume_parser/core/models` | Adapted: `Experience` gained `achievements`, languages gained CEFR, the required-but-unknowable `certif_id` became optional `credential_id` / `credential_url`, and the summary moved into `DocumentMetadata`. |
| `core/schemas/skills.py` | new, using ideas from `resume_parser/core/models/graph.py` | `SkillMention` (evidence, explicit/inferred, source) and `Skill` (strength, recency, years). |
| `core/text/file_type.py` + `tests/test_file_type.py` | `resume_service/validator.py` and its tests | Byte-level PDF/DOCX check. |
| `core/prompts/system_base.md` | the prompt in `extractor-demo/extract.py` | Shared rules: no fabrication, keep wording, evidence for skills. |
| `eval/dataset/cvs/` (256 CVs, gitignored) | `extractor-demo/data/` | Raw material for the §17 evaluation set. These are real people's CVs, so keep them out of git and out of non-trusted nodes. |
| §4 stage 0 and §13 "pyfac site integration" | `resume_service/main.py`, `storage.py`, `db.py` | Quarantine → clean upload flow, streaming size limit, per-user lease (now on the site side), idempotent delete. |
| §7 deterministic task ids | `resume_parser/core/pipeline/parser.py` | |

Not kept: the LangChain dependency (replaced by the small `LLMClient` protocol in §12), the TiDB/MySQL repository (replaced by Postgres), and the in-memory mock storage (replaced by the `local` blob backend).

### From talent-matcher

[TalentMatch](https://github.com/AymenBenJdidia/talent-matcher) (teammate Aymen's system; cloned at `../talent-matcher`, commit `73d5fd5`) is the single-machine pipeline this project took its inspiration and its proven pieces from (it is not a dependency). It runs on one machine with Ollama, ESCO and SQLite. Its phases 1–3 do what our stages 1, 3 and 5 do on a single laptop, and they were checked against 255 distinct real CVs. We distribute that work across laptops and reuse its proven pieces:

| Kept as | From | Notes |
|---|---|---|
| `core/text/extract.py`, `layout.py`, `ocr.py` + `tests/test_extract_text.py` | `modules/phase1/parser.py`, `layout.py`, `ocr.py`, `tests/test_phase1.py` | The file → text code: column reading order, OCR of scanned/mixed pages with word merging, blank-page and native-word-gap detection. Adapted to bytes in, numbered lines out, document error codes, and `OcrUnavailable` as an executor error. 15 tests, including real Tesseract. |
| `core/evidence.py` + `tests/test_evidence.py` | `_evidence` (phase 2) and `normalize` (phase 3) | Literal, boundary-aware evidence matching replaces the fuzzy ratio originally planned. |
| `core/schemas/text.py`, `ResumeGate`, linking fields on `Skill`, `kind` on `SkillMention` | phase 1 page records, `verification.py`, phase 3 `Resolution` | |
| `core/prompts/resume_gate.md`, `skills_rules.md`, `link_validation.md` | `verification.py`, `extractor.py`, `semantic.py` | Prompt rules tuned on real CVs (headings vs skills, French examples, the equivalence judgement). |
| `data/ontology/it_skills.json`, `custom_skills.example.json`, `esco/*.zip` (gitignored) | `data/`, repo root | 79 local IT concepts (two of them groups of alike skills) + the ESCO 1.2.1 en/fr CSV archives. |
| Stage 5 design, spec 01 §5.1 / §6.1 | `modules/phase3/` + `docs/phase3.md` | Exact-label precedence, alias handling, top-5 retrieval, candidate-restricted validation, ≥ 0.90 threshold, technology identity rule, decision cache. To be re-implemented on Postgres + pgvector instead of SQLite. |
| Defaults `qwen3:4b` / `qwen3-embedding:0.6b` @ 256 dims, Ollama `think: false`, truncation handling | phase 2/3 Ollama calls | |

Not taken: the SQLite storage and CLI (replaced by Postgres and the orchestrator), the dashboard, and the monolithic multi-pass extraction (replaced by per-section tasks). Phases 4–6 (job/PFE ingestion, matching, evaluation) stay in TalentMatch and consume our output through the export in §13. The phase 2 extraction passes (overlapping 1 800-character windows for atomic skills, a line-range "evidence repair" call when a quote fails) are good candidates for the `extract.*` and `one_shot` handlers in spec 03.

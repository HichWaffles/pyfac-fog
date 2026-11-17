# PYFAC 12 admin

What is in the resume queue, the health of the system, the team's laptops and who may sign in. Its own Next.js app
and container, so the orchestrator's API key never sits next to the public site.

- **Queue & health** (`/`): jobs by status with the oldest queued and running, the last 24 h (done, failed, median
  minutes), active tasks by type, the submission and poison queues, webhooks waiting for the site, failures of the
  last 7 days by cause (the document's, which the student is told about, or ours, which are retried), stalled jobs,
  and health checks: database, LLM, embeddings, ClamAV, ontology index. Refreshes every 15 s while the tab is visible.
- **Laptops** (`/laptops`): enrolled workers with role (LLM, embeddings), connection, last seen; create a one-time
  enrollment token (shown once); revoke a laptop.
- **Recruiting** (`/recruiting`): the share of students each sponsor tier sees on the recruiting site, each sponsor's
  description and key skills (admins only: the pool is the students closest to them, 0.7 × the description's
  cosine + 0.3 × the share of key skills a student has), its recruiters (Google emails), a preview of
  its pool with each student's closeness, and what recruiters did. Admins themselves can sign in there and see
  everyone.
- **Skill links** (`/skill-links`): what the model added to the ontology (new tools, groups of alike skills, kind-of
  links, implies links such as React → JavaScript), approved as proposed; an admin rejects what's wrong, and that
  decision is final. Implies links can also be added by hand, by the two skills' names.
- **Ontology** (`/ontology`): the whole ontology (ESCO, the local IT vocabulary, what the model added) as nested
  circles drawn with sigma.js: zoom into a circle to go down the tree, search with `/`, click a concept to see what
  it's a kind of, what's under it, its names, what it implies or is implied by, and ESCO's other links. The open concept is in the address (`?c=`).
- **Admins** (`/admins`): the owner (`OWNER_EMAIL`) adds or removes the Google emails allowed to sign in (other admins
  see the list only; recruiters are any admin's to manage, on *Recruiting*), and the activity log: every sign-in
  (refused ones too) and every change of access or settings (`admin_events`).

Nothing here shows CV content or who a CV belongs to: counts, statuses, error codes, job ids, laptop names.

## Access

Google sign-in. An email may sign in when it is in `ADMIN_BOOTSTRAP_EMAILS` (always, so nobody can lock everyone
out) or in the extractor database's `admin_users` table (managed from `/admins`). The check runs at sign-in and again on
every page and action, so a removed admin loses access at their next click. Sessions last 8 hours.

## Run

```bash
cp .env.example .env.local      # fill in the values (see the comments)
npm install
npm run dev                     # http://localhost:3100
```

Add `<AUTH_URL>/api/auth/callback/google` to the Google OAuth client's redirect URIs (the site's client works).

Where the data comes from (all from the server, never the browser):

- **The extractor's database**, as the read-only role `pyfac_admin` (`ADMIN_DATABASE_URL`): status views, the health
  snapshot the orchestrator writes every minute while awake, the allowlist and enrollment tokens. Never profiles, CV
  text or task data (`resume_extractor/orchestrator/migrations/0008_admin_views.sql`). So opening the app never wakes
  the scaled-to-zero extractor, and it still shows what is wrong when the extractor won't start.
- **The submission queue's depth**, from Azure Storage with the app's managed identity (`AZURE_STORAGE_ACCOUNT`).
- **The orchestrator's API**, only to revoke a connected laptop (it drops the live session): `ORCHESTRATOR_URL`,
  `ORCHESTRATOR_API_KEY`.

## Deploy

The image is built by `.github/workflows/containers.yml` (`ghcr.io/<owner>/pyfac-admin`). Run it as its own Container
App with external ingress on port 3100 and the variables of `.env.example`; `ORCHESTRATOR_URL` is the orchestrator
app's address. Not deployed yet.

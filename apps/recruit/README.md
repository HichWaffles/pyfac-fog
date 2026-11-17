# PYFAC 12 recruiting (recruit.pyfac.com)

Where PYFAC 12's sponsors go through the students who shared their resume: search, filter by what they study, their
school and their skills, open a profile and the CV, or download every CV at once (a zip with a `students.csv`). Its own
Next.js app and container (min 1 replica: no cold start), holding no data and no database login.

## Access

Google sign-in. Who may sign in, and what they see, is decided by **pyfac-retrieval**
(`resume_extractor/retrieval`), asked at sign-in and on every page and request:

- **Recruiters**: Google emails an admin adds to a sponsor in the admin app (*Recruiting*). Each sees a share of the
  students set per sponsor tier, the ones closest to their sponsor's description. The share and the description are
  for admins only: nothing on this site shows them or says that the list is a selection. Search, filters and the
  download only ever cover that list.
- **Admins** (the admin app's allowlist and bootstrap emails): every student with a reviewed resume.

Searches, from a few words to a project's description, are read by the model once per wording into must-have and
nice-to-have skills, locations, what the students study, schools, topics and names, cached for good, then matched by
code; a search is at most 600 characters, and never waits more than 8 s for its reading (it runs on the words as
typed meanwhile). The reading shows under the search box as chips the recruiter steers: a tap moves a skill between
must-have and a plus, × removes anything, and a skill can be added (the pool's own skills are suggested). What it
said they study and where become ticks in the sidebar. An edited reading is sent back with the words it belongs to,
so it needs no model.

Each student card says what the student has of the skills asked (had, near, missing: "Has 2 of 3 must-haves") and
the CV entries that show them; the profile, opened from a search, has the same under "For your search". When nobody
has every must-have, the list says so and how many each one made a plus would leave; when nobody matches, it offers
one filter fewer with how many that finds.

A removed recruiter loses access at their next click. Every sign-in, search, profile, file and download is recorded
(`recruit_events`, shown in the admin app), and opening profiles, CVs and downloads are limited per hour.

## Run

```bash
cp .env.example .env.local      # fill in the values (see the comments)
npm install
npm run dev                     # http://localhost:3200
```

Add `<AUTH_URL>/api/auth/callback/google` to the Google OAuth client's redirect URIs. pyfac-retrieval must be running
(`python -m retrieval` in `resume_extractor/`, with `RECRUIT_SECRET` set to the same value).

## Deploy

The image is built by `.github/workflows/containers.yml` (`ghcr.io/<owner>/pyfac-recruit`); `infra/deploy-recruit.sh`
creates it and pyfac-retrieval. Not deployed yet.

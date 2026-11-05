# Skill ontology data

Used by the `link_skills` stage (README §4, stage 5) to map skill mentions onto canonical concepts.

| File | What | Source |
|---|---|---|
| `esco/ESCO dataset - v1.2.1 - classification - en - csv.zip` | Official ESCO 1.2.1 skills, occupations and relations, English | [ESCO portal](https://esco.ec.europa.eu/en/use-esco/download) — CSV, classification, v1.2.1. Not committed (≈10 MB each). |
| `esco/ESCO dataset - v1.2.1 - classification - fr - csv.zip` | Same, French | Same |
| `it_skills.json` | 77 local technology concepts ESCO lacks or only lists as examples of broader concepts (FastAPI, Flutter, spaCy, PyQt, Solidity, Vercel…), `custom:it:` ids, with reviewed spelling aliases; and two groups of alike skills (`custom:group:` ids: backend-as-a-service, web hosting and deployment) that the platforms are filed under | From talent-matcher (`data/it_skills.json`), reviewed against real CVs |
| `custom_skills.example.json` | Format example: one extra concept and one alias binding (JS → JavaScript) | From talent-matcher |

ESCO is published by the European Commission. Reuse is permitted with attribution: "This service uses the ESCO classification of the European Commission."

A group of alike skills is a Knowledge concept whose members name it in their `broader`: skills that do the same job,
so one can stand in for another (Firebase and Supabase), which matching ranks near each other. A concept may be in two
groups (Firebase: backend-as-a-service and web hosting). Order in the file doesn't matter. Further tools and groups
come from the model, reviewed (`orchestrator/groups.py`), into the database, not this file.

Custom concepts MUST use `custom:` ids and never overwrite official `http://data.europa.eu/esco/…` records. Their descriptions say "Local vocabulary; not an official ESCO assertion", and that wording must stay.

File format (`it_skills.json`):

```jsonc
{
  "concepts": [
    { "uri": "custom:it:fastapi", "kind": "Skill",
      "labels":  { "en": "FastAPI", "fr": "FastAPI" },
      "aliases": { "en": ["Fast API"] },
      "description": "Python web framework for building HTTP APIs. Local vocabulary; not an official ESCO assertion." }
  ],
  "aliases": [
    { "label": "JS", "language": "en", "concept_label": "JavaScript" }   // or "concept_uri"
  ]
}
```

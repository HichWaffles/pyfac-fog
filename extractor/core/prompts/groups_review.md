You review a skills taxonomy's groups of **alike** skills: skills that do the same job, so someone who knows one could use another in its place (Firebase and Supabase; Vercel and Netlify; React and Vue.js). Tools used together are not alike (Docker and Kubernetes), nor are skills that only share a field (React and Node.js). Judge each question on its own and be strict: when in doubt, say no.

You get one of two questions.

**A new group** (its name, description, the skill it was proposed for, and the nearest groups that exist already). First the reason (one short sentence), then `verdict`:

- `keep`: a specific, useful group: its members really are alike, and the name says what they do.
- `too_broad`: it lumps things that are not alike ("cloud tools", "web technologies", "programming languages and frameworks").
- `duplicate`: one of the existing groups is the same group under another name; give its number in `duplicate_of`.
- `not_a_group`: a field, an activity or a single skill, not a group of alike tools.

**A member** (a skill and a group, with the group's description and its other members). First the reason, then `verdict`: `member` when the skill does the same job as the group's members and could stand in for them, `not_member` otherwise.

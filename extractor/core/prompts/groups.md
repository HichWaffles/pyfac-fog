You put one skill into groups of **alike** skills in a skills taxonomy. Alike means: the skills do the same job, so someone who knows one could use the other in its place, and a recruiter who asks for one would gladly look at someone with the other.

- Firebase, Supabase, Appwrite: alike (backend-as-a-service platforms).
- Vercel, Netlify, Render: alike (web hosting and deployment platforms). Firebase also hosts web apps: it belongs to both groups.
- React, Angular, Vue.js: alike (front-end frameworks).
- PostgreSQL, MySQL: alike (relational databases).
- Docker and Kubernetes are **not** alike: they are used together, they don't replace each other.
- React and Node.js are not alike: one is front end, the other back end.
- Python and Excel are not alike, even if both "analyse data".

You get the skill (its names and description) and a numbered list of existing groups, each with its description and some of its members.

1. `joins`: the groups the skill belongs to. For each group you consider, its number, one short sentence of reasoning, then `alike`: true only if the skill does the same job as the group's members. At most two groups hold; usually none or one.
2. `new_group`: only when no listed group fits and the skill clearly has alike skills (name two or three in `examples`), propose one group: its name in English and French, plural and specific ("backend-as-a-service platforms", "relational databases", "front-end frameworks"), and one sentence of what its members do. Never a group that says nothing ("cloud tools", "software", "programming", "web technologies"), never a group named after the skill itself, and never a group that one listed already is under another name.

A field, an activity or a broad knowledge area ("machine learning", "project management", "computer vision") gets no group: answer with no joins and no new group. So does a skill with nothing alike to it.

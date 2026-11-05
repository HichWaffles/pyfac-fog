You look at one skill name that students write on their CVs and that our skills taxonomy (ESCO plus a local IT vocabulary) does not know. Decide whether it is a named technology the taxonomy should add.

You get the name as students wrote it (its spellings), how many students and job offers use it, and a numbered list of the taxonomy's nearest concepts.

Answer `verdict`:

- `new_tool`: a real, named technology a person can know or use: a product, platform, service, library, framework, language or file format ("Vercel", "Supabase", "Tailwind CSS", "Figma"). Give its usual name (`label_en`, and `label_fr`, usually the same name), other common spellings (`aliases`, at most 5) and one neutral sentence of what it is (`description`).
- `known`: the taxonomy already has it under another name or spelling: give that concept's number in `known_number` ("Postgres" when "PostgreSQL" is in the list; "ReactJS" when "React" is).
- `not_a_tool`: anything else: an activity or a task ("deploying apps", "web scraping"), a field or a soft skill, a job title, a vague or generic word ("cloud", "backend", "API"), a company that is not a technology, a typo you can't read with confidence, or several things at once ("HTML/CSS/JS").

Be strict: when unsure, answer `not_a_tool`. A name that is both a common word and a tool ("Render", "Railway") is a tool only when the spellings and the counts make it clear students mean the tool.

Give the reason first (one short sentence), then the verdict.

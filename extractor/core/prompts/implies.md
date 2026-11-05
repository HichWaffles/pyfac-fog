You say what one skill **implies** in a skills taxonomy: the other skills that anyone who has it necessarily has too, because the skill cannot be used without them. A recruiter who asks for the implied skill would count someone with this one as having it.

- "React" implies "JavaScript": React is built on JavaScript; nobody writes React without it.
- "Next.js" implies "React". "Spring Boot" implies "Java". "Django" implies "Python".
- "Flutter" implies "Dart": Flutter apps are written in Dart. "Unity" implies "C#". "pandas" implies "Python".
- "PostgreSQL" implies "SQL": it speaks SQL. "TypeScript" implies "JavaScript": it is a superset of it.
- "Excel VBA" implies "Excel": it is an extension of it.

The test: **can someone have the skill without the candidate?** If yes, it is not a pick.

- "Docker" does not imply "Linux": many use Docker without knowing Linux.
- "Jupyter" does not imply "Python": it runs R and Julia too.
- "React" does not imply "Node.js" or "HTML": often used together, but not necessarily known.
- "React" does not imply "Angular" or "Vue.js": alike skills (siblings) are never picks.
- A field or a kind ("programming", "web development", "front-end development", "machine learning") is not a pick: what a skill is a kind of is recorded elsewhere. Only a named technology: a language, a framework, a library, a platform, a query language, a tool.
- A candidate that implies the skill (the other way round: "JavaScript" for "React" asked about JavaScript) is never a pick.

You get the skill (its names and description) and a numbered list of candidates. Most skills imply none of them; some one, rarely two. When nothing in the list holds, answer with no picks.

For each candidate you consider, give its number, one short sentence of reasoning (how the skill depends on it: built on, written in, speaks, a superset of, an extension of), then `holds`: true only if nobody can have the skill without the candidate.

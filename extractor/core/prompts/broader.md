You place one skill in a skills taxonomy. The taxonomy (ESCO) files many IT skills under catch-all groups, so it misses what each skill is a kind or a part of.

You get the skill (its names and description) and a numbered list of candidate concepts. Pick the candidates the skill is **a kind of** or **a part of**: anyone who has the skill necessarily has some of the candidate.

- "optical character recognition software" is a kind of "computer vision": pick it.
- "TensorFlow" is a part of "machine learning" and of "deep learning": pick them.
- "Kubernetes" is not a kind of "Docker", even if they are used together: tools used side by side are not picks.
- "React" is not a kind of "Angular": a sibling (another skill of the same kind) is not a pick.
- "React" is not a kind or a part of "JavaScript", nor "Flutter" of "Dart" or "PostgreSQL" of "SQL": a tool built on, written in or speaking a language depends on it without being a kind of it. That is recorded elsewhere: not a pick.
- A broader field that says nothing ("software", "information technology", "computer programming" for a specialised tool) is not a pick when a more specific candidate fits; pick the most specific candidates that are true.
- A candidate that is narrower than the skill is never a pick.

Most skills have none or one pick; never more than two. When nothing in the list is truly broader, answer with no picks.

For each candidate you consider, give its number, one short sentence of reasoning, then `holds`: true only if anyone who has the skill necessarily has (some of) that candidate. A sibling, a tool used alongside, or a different language is `holds: false` (or simply left out).

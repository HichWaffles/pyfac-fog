You review one proposed link in a skills taxonomy: does having skill A mean having skill B? Judge it on its own. You get both skills, A and B (names and descriptions).

First give the reason (one short sentence). Then answer `implies`: true only if **nobody can have A without having B**, because A is built on B, written in B, speaks B, is a superset or an extension of B.

- A "React", B "JavaScript": true (built on it).
- A "Flutter", B "Dart": true (written in it). A "PostgreSQL", B "SQL": true (speaks it).
- A "JavaScript", B "React": false (the other way round).
- A "Docker", B "Linux": false (often together, not necessary). A "Jupyter", B "Python": false (runs other languages).
- A "React", B "Angular": false (alike, not implied).
- A "React", B "web development": false (a field or a kind is not an implies link).

Be strict: when in doubt, answer false.

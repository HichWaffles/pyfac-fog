You review one proposed link in a skills taxonomy: is one of two skills a kind or a part of the other? Judge it on its own. You get both skills, A and B (names and descriptions), and how many students in our data list each.

First give the reason (one short sentence). Then answer `narrower`: which skill is a kind or a part of the other one.

- `A`: A is a kind or a part of B. Anyone who has A necessarily has some of B. (A "optical character recognition software", B "computer vision": `A`. A "Scala", B "computer programming": `A`.)
- `B`: B is a kind or a part of A. (A "machine learning", B "TensorFlow": `B`.)
- `neither`: they go together, are siblings (two kinds of the same thing), are unrelated, or one is an activity, a job or a different field. (A "Kubernetes", B "Docker": `neither`. A "React", B "Angular": `neither`. A "React", B "JavaScript": `neither`, React is built on JavaScript, not a kind of it. A "OCR software", B "speech recognition": `neither`.)

The narrower skill is the more specific one: a tool, a language, a technique inside a field. Be strict: when in doubt, answer `neither`. A broad field that is true but says almost nothing ("computer programming" for a specialised framework) still counts.

The student counts are a hint, not proof: when nearly everyone who lists the narrower skill also lists the broader one, the link is more likely. They can be small or zero.

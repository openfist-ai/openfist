# Skill drafts

Files here are written by OpenFist itself from its own verified runs:

- a planner-driven run that was verified, clean, and exactly one host script that printed something (11ai);
- any verified multi-step run the learner kept as a procedure (11fr SI2): its steps, the goal's slots as `{{slot}}`.

A bench run never writes one (the bench's goals are the exam), and one procedure is drafted once.

Each night after the self-improvement cycle, OpenFist checks the drafts that are not on yet and switches on the ones
that pass (11fr.1, his decision: autonomous by default): the file loads, every tool it uses is one the service may
use, its trigger takes no bench goal (fixed, regression or held-out) and no other skill's example, and -- for a draft
that only reads -- one run of it succeeds and prints something. A draft that changes the machine is switched on
without being run unattended and always asks first when it runs. A draft that fails stays off with the reason
(tried again on later nights, at most three times).

The night's verdicts and your own on/off live in `.gate` beside the drafts, never in a draft file. Your word wins:
"turn off the skill <name>" (or the Turn off button in Capabilities -> Skill drafts) keeps it off for good;
"turn on the skill <name>" turns one on. The API: `POST /api/skill-packs/drafts/<name>/enable` with
`{"enabled": false}` to turn one off.

Move a draft you like into `skill-packs/` (and improve its triggers) to make it a shipped skill.

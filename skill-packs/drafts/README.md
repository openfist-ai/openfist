# Skill drafts

Files here are written by OpenFist itself (§11ai): when a planner-driven run was verified, was
clean, and consisted of exactly one host script that printed something, the run becomes a draft
skill file -- `enabled: false`, named after the goal, the goal as its trigger and first example.

Nothing here routes until you enable it: `POST /api/skill-packs/drafts/<name>/enable`, or flip
`"enabled": true` in the file and `POST /api/skill-packs/reload`. Read the script first; a draft
that looks like it changes the machine is written with `confirm: true`.

Move a draft you like into `skill-packs/` (and improve its triggers) to make it a shipped skill.

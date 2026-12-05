# Development history

This repository was created on December 4, 2026. OpenFist itself is older. It has been developed since at least
March 2026 in a private Git repository, and this public repository receives exported snapshots of that work. This file
records the dates so that the difference is clear.

## The record

| | |
|---|---|
| Author | Aaron Reed |
| Earliest file dates on the development computer | March 21, 2026. The project's first files were created at 12:03 PM Pacific time, and the project folder itself at 6:53 PM. Only third-party libraries in it carry older dates (their vendors' build dates). |
| First commit in the private repository | March 22, 2026, 14:05 Pacific time: `dad32cbd6413721731a7d50cca14093a6a78bcdd`. It already held 28 files and 4,509 lines of working code. |
| Commits in the private repository by December 4, 2026 | 368 |
| This public repository created | December 4, 2026 |
| First public snapshot | `5a6b7a8`, exported from private commit `1de04de86660a6c28961080b8b18fdd59c579d5e` (December 4, 2026) |

## How the two repositories relate

- All development happens in the private repository. It keeps the full history, every commit since March 22, 2026
  with its date, and that history is never rewritten.
- This public repository only receives snapshots. An export tool reads the files of one private commit, leaves out
  internal planning notes and anything that identifies private machines or accounts, checks the result, and publishes
  it as one commit. Each public commit's message names the private commit it came from: "Sync from <short hash>
  (<date>)".
- The public history therefore starts on December 4, 2026, while each snapshot stands for the private history up to
  the commit it names. The private repository can be produced to show that history.

## Before this repository

Earlier on December 4, 2026, a public repository at this same address briefly published a snapshot of private commit
`7d6c608` under the GNU AGPL-3.0. It was made private and deleted the same day, and this repository was created in its
place under the PolyForm Noncommercial License 1.0.0 (see [LICENSE](LICENSE) and [NOTICE](NOTICE)).

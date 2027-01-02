# Contributing to OpenFist

Thanks for wanting to help. Reports from other graphics cards, bug reports, reproductions and small
focused fixes are the most useful contributions right now. [ROADMAP.md](ROADMAP.md) says what works today
and where help is wanted.

## What is welcome

| What | How |
|---|---|
| Bug reports | An issue, with what you asked, what happened and the log lines |
| Testing on your graphics card | One command and an issue, see below |
| Benchmarks | An issue; the method is in [docs/BENCHMARKS.md](docs/BENCHMARKS.md) |
| Another model | A proposal first, then a pull request |
| Documentation | A pull request |
| A new feature | A proposal first: please wait for an answer before writing code |
| The core architecture (the agent loop, permissions, the sharing of the card) | The owner reviews every change personally; discuss it first |
| The commercial roadmap | The owner's own |

## Test it on your graphics card

With OpenFist installed and running, in its folder:

```
python scripts/pyruntime.py run scripts/bench/run_bench.py --gpu-report
```

It times the model, runs ten small tasks in a folder of its own, and writes a report: your card, driver, memory,
system and model, the speed, and how each task went. It takes a few minutes and opens no window. It leaves out your
name, your PC's name, paths and addresses, and sends nothing. Read it, then paste it into a **GPU compatibility
report** issue.

## Before you start

- **Bugs:** open an issue with what you asked OpenFist to do, what it did, and the relevant lines
  from its logs. Logs are the first thing we will ask for.
- **Features:** open an issue to discuss it before writing code. OpenFist is a one-person project
  with firm design rules, and an early conversation saves your time.
- **Security problems:** do not open an issue. See [SECURITY.md](SECURITY.md).
- **Questions and ideas:** the [OpenFist Discord](https://discord.gg/SBNfVxxeW2) is the place to talk them through before
  they become an issue.

## The rules a change has to follow

1. **Tests come with the change.** Every behaviour change carries a test, and a new check or guard
   carries a test that is seen to fail without it.
2. **Nothing machine-specific.** No host names, LAN addresses, user names, folder layouts or
   personal details in code, tests or defaults. Use `example.com`, the documentation address
   ranges (192.0.2.0/24, 198.51.100.0/24, 203.0.113.0/24) and made-up names.
3. **Local by default.** Any new path that sends data off the machine is off by default, needs the
   owner's explicit opt-in, refuses rather than redacts credentials, and appears in the egress log.
4. **Fewer scripts, not more.** Add a switch to an existing entry point instead of a new script.
5. **Windows, macOS and Linux.** A change to one start or stop script needs its twin changed too.

Run the whole suite before you open a pull request:

```
python -m pytest -q
```

## How pull requests are merged

Day-to-day development happens in a private upstream repository, and this repository receives a
cleaned snapshot after each release. Accepted pull requests are applied upstream by hand and appear
here in the next snapshot, with you credited in the release notes. Your pull request will be closed
once it has been applied, not merged directly.

## Contributor terms

So that OpenFist can stay free for individuals and still be offered to companies under a commercial
license, every contribution is made on these terms. By submitting a contribution you confirm that:

1. you wrote it, or otherwise have the right to submit it under these terms;
2. it is licensed to everyone under the PolyForm Noncommercial License 1.0.0, with the additional
   permission in [NOTICE](NOTICE); and
3. you grant Aaron Reed, and anyone he later transfers OpenFist to, a perpetual, worldwide,
   non-exclusive, royalty-free, irrevocable license to use, copy, modify, distribute and sublicense
   your contribution, including under commercial licenses and licenses other than the one above.

You keep the copyright in your contribution. Add this line to each commit to confirm the above:

```
Signed-off-by: Your Name <your.email@example.com>
```

(`git commit -s` adds it for you.)

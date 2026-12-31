# Benchmarks: the same model alone, and through OpenFist

Does the software around a model make it do more? To find out, the same model gets the same tasks on the same PC twice:
once in a plain tool loop, and once through OpenFist. Code checks the outcome of every task (the file, the number, the
sheet's rows). No model grades anything.

<!-- numbers: written by run_bench.py --publish -->
2026-12-30, `gemma4:26b`, 92 tasks, 2 runs of each on each side. Every run: [`benchmarks/2026-12-30-versus.json`](benchmarks/2026-12-30-versus.json).

| Kind of task | Model alone: completed | OpenFist: completed | Model alone: median s | OpenFist: median s | Model alone: tokens | OpenFist: tokens |
|---|---|---|---|---|---|---|
| Fresh: written for this comparison | 24/24 | 11/24 | 10.9 | 8.9 | 401,504 | 456,931 |
| Files, documents, pictures and PDFs | 88/88 | 88/88 | 9.3 | 1.9 | 1,259,760 | 7,330 |
| Spreadsheets and Word files | 23/28 | 28/28 | 14.8 | 6.1 | 576,469 | 6,582 |
| Sound | 11/14 | 14/14 | 11.9 | 2.0 | 288,443 | 0 |
| Video | 10/10 | 10/10 | 8.1 | 2.3 | 66,708 | 0 |
| Questions | 12/12 | 12/12 | 4.1 | 1.5 | 71,635 | 26,901 |
| Web pages | 6/6 | 6/6 | 6.3 | 1.1 | 66,434 | 0 |
| A script to write | 2/2 | 2/2 | 8.2 | 2.9 | 18,593 | 1,970 |
| **All** | **176/184** | **171/184** | **9.5** | **2.0** | **2,749,546** | **499,714** |

| Over all runs | Model alone | OpenFist |
|---|---|---|
| Model calls | 720 | 246 |
| Tool calls that failed | 50 | 39 |
| Timed out | 0 | 0 |
| Times it stopped to ask the owner | 0 | 2 |
| Calls the bench refused (outside the task's folder) | 4 | 0 |
| Total time | 42.7 min | 17.9 min |
| Most graphics memory in use (everything on the card) | 23.4 GB | 23.4 GB |

**Where OpenFist lost** (completed less often, or as often but over 1.5 times slower):

- `fresh.log_errors`: model alone 2/2, OpenFist 0/2
- `fresh.log_slowest`: model alone 2/2, OpenFist 0/2
- `fresh.json_value`: both 2/2, but OpenFist took 8 s against 5 s
- `fresh.letters`: model alone 2/2, OpenFist 0/2
- `fresh.two_sheets_total`: model alone 2/2, OpenFist 1/2
- `fresh.empty_files`: model alone 2/2, OpenFist 0/2
- `fresh.markdown_table`: model alone 2/2, OpenFist 0/2
- `fresh.phones`: model alone 2/2, OpenFist 1/2
- `fresh.date_names`: model alone 2/2, OpenFist 1/2
<!-- /numbers -->

## The two sides

- **Model alone.** The loop most people would write first: a short system prompt, the model's own tool calls, the
  results fed back until it answers. It has no routing, skills, planning, verification or retries. It is made as strong
  as a plain loop honestly is: it gets the same host tools OpenFist uses for files, documents, media, scripts and web
  pages, each with a proper description, and the model may think before it acts. The code is
  [`plain_agent.py`](../scripts/bench/plain_agent.py).
- **OpenFist.** The running service, asked the way you would ask it.

Both use the same model, context size and graphics card, and each task runs on one side and then on the other. OpenFist
chooses its own sampling for some steps, such as planning; the plain loop uses the service's default.

## Read these numbers with care

- **Most of these tasks are OpenFist's home ground.** They come from the bench OpenFist is tested against every night,
  and many of its fast paths were built because a task there failed. That favours OpenFist. The *fresh* row is the
  fairer one: twelve tasks written for this comparison before either side had run them.
- **A fast path uses no model.** Where OpenFist shows no tokens, code did the work, not the model. That is the point of
  it, but it only helps with requests it recognises.
- **OpenFist may remember.** The second run of a task on its side can reuse the model's answer from the first, which
  makes it quicker and cheaper but no more right.
- **Desktop tasks are not compared.** A plain loop has none of OpenFist's guards, so it is not given the mouse, the
  keyboard or anyone's open windows. It may also change files only in the task's own folder; the table counts how often
  the bench refused a call.
- **Tasks about OpenFist's own features are left out**, such as reminders, lists and its skills, because a plain loop has none.
- **The times carry some noise.** The run was done in more than one sitting, and other programs and tests were running on
  the PC during part of it. The two sides take turns, so both were affected; what was completed is checked by code either way.
- **One PC, one model.** Results from other cards are welcome: see [Contributing](../CONTRIBUTING.md).

## Run it yourself

With OpenFist running, from its folder:

```
python scripts/bench/run_bench.py --versus --repeats 2
```

It prints the tables for your PC and saves every run under `scripts/bench/results/`. A run that was
stopped goes on with `--resume` and the name of its file. The tasks are in
[`tasks.json`](../scripts/bench/tasks.json) and [`tasks.fresh.json`](../scripts/bench/tasks.fresh.json).

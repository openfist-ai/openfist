# Benchmarks: the same model alone, and through OpenFist

Does the software around a model make it do more? To find out, the same model gets the same tasks on the same PC twice:
once in a plain tool loop, and once through OpenFist. Code checks the outcome of every task (the file, the number, the
sheet's rows). No model grades anything.

<!-- numbers: written by run_bench.py --publish -->
No full run has been published yet. The first one is under way, and its numbers go here whichever side they favour.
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
- **One PC, one model.** Results from other cards are welcome: see [Contributing](../CONTRIBUTING.md).

## Run it yourself

With OpenFist running, from its folder:

```
python scripts/bench/run_bench.py --versus --repeats 2
```

It prints the tables for your PC and saves every run under `scripts/bench/results/`. A run that was
stopped goes on with `--resume` and the name of its file. The tasks are in
[`tasks.json`](../scripts/bench/tasks.json) and [`tasks.fresh.json`](../scripts/bench/tasks.fresh.json).

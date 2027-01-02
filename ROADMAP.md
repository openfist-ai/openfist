# Roadmap

What works today, what is still experimental, and where help is wanted. There are no dates here: OpenFist is a
one-person project. What it aims at: making the models and the graphics card you already have do more.

## Works today

Used every day on Windows 11 with one 24 GB NVIDIA RTX 3090.

- **One card, shared on purpose:** language, image, voice and music models take turns, and a game comes first.
- **Files, documents, spreadsheets, pictures, sound and video**, most of them without a model call. The numbers are in
  [docs/BENCHMARKS.md](docs/BENCHMARKS.md).
- **Desktop control on Windows**, with the result read back from the screen.
- **Long work** that survives restarts, schedules, reminders and a phone on your own network.
- **Tools for outside coding agents** over MCP: jobs, checked file edits, big logs read on the PC.
- **A nightly self-test** that tries one change at a time and keeps it only when nothing gets worse.

[docs/CAPABILITIES.md](docs/CAPABILITIES.md) has the whole list.

## Experimental

The code is there; real use is thin.

- Other NVIDIA cards, AMD cards through ROCm on Linux, and Apple GPUs through Metal.
- macOS and Linux as the main machine. Desktop control is measured on Windows only.
- Requests about your files that no recipe covers: the model works these out step by step, and code checks the result.
- Training a small adapter on the night's own results. None has been kept yet.

## Next

- OpenFist in its own Windows session, so it can use programs while you use yours.
- More kinds of everyday task, each measured before and after.
- Larger models on the same card, if one proves fast enough.

## Where help is wanted

- **A report from your graphics card.** One command, a few minutes: see [CONTRIBUTING.md](CONTRIBUTING.md#test-it-on-your-graphics-card).
- **Smaller cards (8 to 16 GB):** which models work well enough, and what breaks first.
- **macOS and Linux:** what the installer gets wrong.
- **Benchmarks** of the same model alone and through OpenFist, on other hardware.

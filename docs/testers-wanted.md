# Testers wanted (a post, ready to use)

> **Got a graphics card that isn't an RTX 3090? OpenFist could use ten minutes of it.**
>
> OpenFist makes the local AI models and the GPU you already have do more: it shares one card between language, image
> and voice models, works on your files and your desktop, and has code check the result. It has been measured on
> exactly one setup: Windows 11 with a 24 GB RTX 3090. I would like to know how it does on yours.
>
> Most useful right now: NVIDIA cards with 8 to 16 GB, AMD cards on Linux, and Apple silicon.
>
> 1. Install it (one command, in the README). It downloads tens of gigabytes of models, so that part takes a while.
> 2. Run `python scripts/pyruntime.py run scripts/bench/run_bench.py --gpu-report` in its folder.
> 3. Read the report, then paste it into a "GPU compatibility report" issue.
>
> The report holds your card, driver, memory, system and model, the speed, and how ten small tasks went. It leaves out
> your name, your PC's name, paths and addresses, and OpenFist sends it nowhere: you post it. "It did not even start"
> is a useful report too.
>
> OpenFist is source-available and free for individuals: https://github.com/openfist-ai/openfist

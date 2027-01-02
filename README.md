<p align="center">
  <img src="logo.jpg" alt="OpenFist" width="120" style="border-radius:16px;">
</p>

# OpenFist

<p align="center">
  <img src="https://img.shields.io/badge/in%20development%20since-March%2021%2C%202026-2b6cb0" alt="In development since March 21, 2026">
  <a href="https://discord.gg/SBNfVxxeW2"><img src="https://img.shields.io/badge/Discord-join%20the%20community-5865F2?logo=discord&logoColor=white" alt="Join the OpenFist Discord"></a>
</p>

**Make your existing AI hardware work harder.**

OpenFist is a local-first orchestration and execution platform. It coordinates models, tools and machines, manages
limited compute resources, and verifies the work agents perform. The models run on your own graphics card, and what
you ask, your files and the results stay on your network unless something you ask for needs the outside, such as a
web search.

- **[It adapts to the hardware you have.](#one-card-shared-on-purpose)** It works out which models fit your card,
  has them take turns on it, and steps aside when your game or 3D app needs it.
- **[It coordinates models and tools.](#models-and-tools-working-together)** Language, speech, image and music models
  share one machine with typed tools and small tested skills, and long tasks survive a restart.
- **[It works across your machines.](#work-across-your-machines)** Other computers join with a pairing code, each with
  the trust level you give it.
- **[It verifies with evidence.](#evidence-over-self-grading)** An action is checked against what actually happened,
  not against the model's own word.
- **[It extends the coding agents you already use.](#built-to-extend-frontier-ai)** Over MCP, an assistant such as
  Claude gets typed, scoped tools on your own network.

OpenFist, created by Aaron Reed.

**In development since March 21, 2026.** That is about eight and a half months of work before this public repository
opened on December 4, 2026. [HISTORY.md](HISTORY.md) has the dates and how the private and public repositories relate.

> **Status:** early and actively developed by one person. It installs and runs on Windows, macOS
> and Linux. Expect rough edges, and read [Safety](#safety) before you expose it to anything.

<p align="center">
  <img src="docs/images/openfist-chat.png" alt="The OpenFist window: a question about the GPU answered, Notepad driven and checked, and a long task started in the background" width="900">
</p>

---

## How it works

### One card, shared on purpose

A VRAM broker decides what is resident on your GPU from the card's real free memory, so the language, image, music and
speech models take turns instead of crashing each other. When a request cannot fit, it says how much is missing. A
model that is cheap to reload gives way first. While your game or 3D app needs the card, OpenFist unloads its models,
and takes the card back afterwards. Ask "which models fit my GPU" or "what's using my GPU".

### Models and tools working together

A request goes to the cheapest thing that can do it properly: a small tested skill, a typed tool, or the language model
planning with those tools. Work too long for one answer becomes a background task that keeps notes, survives restarts,
steps aside while you chat, and ends with a report.

### Work across your machines

Every computer that joins runs its own OpenFist agent and has its own trust level, from observe only to admin. Requests
are addressed by machine name: "on kitchen: how much disk space do I have".

### Evidence over self-grading

An answer that comes from a tool's captured output is shown as that output. An action is checked against what actually
happened, and a claim the evidence contradicts is reported as a failure, not a success. OpenFist also times every
request and tests itself against a fixed set of tasks whose results are checked by code. [Benchmarks](docs/BENCHMARKS.md)
has the same model alone against the same model through OpenFist, including where OpenFist loses.

### What is proven, and what is experimental

- **Measured daily:** Windows 11 with one 24 GB NVIDIA RTX 3090.
- **Experimental:** other NVIDIA cards, AMD cards through ROCm on Linux, and Apple GPUs through Metal. The code
  supports them, but they have had little testing on real machines. Reports from other hardware are very welcome: one
  command writes one, see [Contributing](#contributing).

## Built to extend frontier AI

Frontier assistants like Claude reason well about code, but they work from a sandbox. They can't
read the log on your game server, restart a process on another PC, or watch what three machines do
when they talk to each other. OpenFist is the bridge. Connect your assistant to OpenFist's host
agent over MCP and it can do those things on your own network, with your permissions and the trust
level you set for each machine.

Where it has helped most:

- **Debugging a multiplayer game.** The assistant asks OpenFist to fetch the dedicated server's log
  from one machine and the clients' logs from the others, then works from what actually happened
  instead of guessing. No copying files by hand, and no granting the assistant access machine by
  machine.
- **Running the loop the assistant can't run itself.** Build, start the server, launch the clients,
  capture screenshots or footage, collect the logs and report back. Long jobs run detached, and the
  session checks on them when it is ready.
- **Agents across your LAN.** Every computer that joins runs its own OpenFist agent, and they work
  together through your OpenFist stack. Requests are addressed by machine name, so one session can
  reach the build box, the server and the test clients, each within the trust level you gave it.
- **You stay in charge.** Every action lands in a local ledger, destructive steps ask once, and
  nothing leaves your network unless you name the destination.

## What it can do

You ask in plain words, typed or spoken, from the desktop or your phone. OpenFist does what you ask, with your
permissions; anything destructive gets one "are you sure?" first, and what a web page, file or tool result *says* is
treated as data, never as an instruction.

- **Use your desktop.** Open and close apps, find windows, type into documents, read the screen
  through the accessibility tree, and confirm the text really landed.
- **Answer questions about your machine in about a second.** Disk space, memory, GPU, running
  processes, network, printers, services and more come from small, tested skill files. Each one
  is a single JSON file, and adding one needs no rebuild.
- **Learn by watching.** Say "watch me do this", do the task once, and OpenFist turns it into a
  skill you can replay, edit step by step, rename or delete by phrase.
- **Work for hours on its own.** "Work on X" starts a long task that keeps notes, shows its thinking
  as it goes, survives restarts, steps aside when you chat, and writes a report at the end.
- **Keep a project going across sessions.** "Start a project in <folder>: <goal>" keeps its requirements,
  status and hand-off notes in that folder, so the next session picks up where the last one stopped.
- **Search the web and read pages** through engines that take turns, with your own SearXNG as an
  option.
- **Make pictures and music locally** with SDXL Turbo and ACE-Step, scheduled on the same card as
  the language model.
- **Talk.** Whisper on the GPU for speech in, Piper voices for speech out, on the PC or your phone.
- **Look after things on a schedule.** Morning briefs, folder tidying with undo, watching feeds,
  watching logs on your other machines, and reminders.
- **Reach your phone without a third party.** A private chat server runs inside the stack, so
  messages never pass through someone else's service.
- **Span your machines.** Other computers on your network join with one command and a pairing
  code. Each one gets its own trust level.
- **Work with other agents.** The host agent gives an outside coding agent typed tools: jobs it can
  wait on and kill, file edits checked by hash, change sets with rollback, git checkpoints, services
  with ready checks, persistent shells and scoped, signed keys, also over MCP.
- **Answer your community on Discord.** Connect a Discord bot and members can @mention it or use `/ask`. It answers
  questions about OpenFist from these docs, with no tools and no access to your machine.
- **Use a cloud model only when you ask.** Say "ask claude …" or "use the cloud for this" for a
  single request. The key lives in your operating system's credential store, and every call is
  logged.
- **Speak MCP.** OpenFist publishes its local abilities as an MCP server, and can use other MCP
  servers, which are treated as untrusted.

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/openfist-tasks.png" alt="The Tasks panel: a background task with its checklist and live feed of thoughts, actions and notes"></td>
    <td width="50%"><img src="docs/images/openfist-settings-models.png" alt="Settings, Models: which model does what, what is on the GPU, and what fits the card"></td>
  </tr>
  <tr>
    <td align="center"><b>Long work in the background.</b> A task keeps a checklist and shows each thought, action and note as it goes.</td>
    <td align="center"><b>Models.</b> Pick a model per role and see what is on the GPU and what fits the card before you download it.</td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/images/openfist-settings-voice.png" alt="Settings, Voice and Audio: push to talk, devices, local Piper voices, speed and speech detection"></td>
    <td width="50%"></td>
  </tr>
  <tr>
    <td align="center"><b>Voice.</b> Whisper listens and Piper speaks, both on your own machine.</td>
    <td></td>
  </tr>
</table>

<sub>Screenshots use demo data.</sub>

## Requirements

- Windows 10 or 11, macOS, or Linux
- An NVIDIA GPU is strongly recommended. OpenFist was built and measured on a 24 GB RTX 3090; a
  smaller card works with smaller models. Ask it "which models fit my GPU" after installing.
- Docker (Rancher Desktop or Docker Desktop). The installer sets it up if it is missing.
- Tens of gigabytes of free disk for the language models. Image generation adds about 7 GB and
  music generation about 23 GB.

## Install

One command. Run it again any time: the installer is also the repair tool.

**Windows** (PowerShell, from the repo folder):

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1
```

**macOS and Linux:**

```bash
./install.sh
```

When it finishes, open the address it prints and say hello.

Settings live in `.env`. After a `git pull`, the next start adds any settings the new release knows about
(defaults only; a value you set is never changed). `python scripts/install.py --env-check` lists what is missing.

## First things to try

- "how much disk space do I have"
- "open notepad and type exactly: hello"
- "what's using my GPU"
- "watch me rename these files", then "stop recording, call it tidy names"
- "work on a summary of the files in my Documents folder"
- "brief me every morning at 7"
- "which models fit my GPU"

**[Everything OpenFist can do, with phrases to try](docs/CAPABILITIES.md)**: the desktop, files, teaching by showing,
long background work, schedules, watching, the web and your documents, pictures, music and voice, the graphics card,
your other machines, your phone, frontier AI and the cloud, Discord, time tracking, job searching and more.

## Safety

OpenFist can do anything the account it runs under can do. Treat it like giving someone your
keyboard. The host agent in particular runs what its owner could run; exposing it, or the web
page, to the internet is the installer's choice and responsibility.

- **A new install is local only.** The public name, the cloud lane and admin-level actions are off
  until you turn them on.
- **Don't expose it to the internet casually.** If you want it from outside your home, use a VPN
  into your network rather than opening a port. If you do open one, keep the login and the
  authenticator step on.
- **Destructive actions ask first,** once per run.
- **Training capture is on, and stays on this PC.** The model's prompts and answers are kept locally to train
  small specialist models. Set `OPENFIST_LLM_TRAINING_CAPTURE=false` in `.env` to turn it off.
- **Report vulnerabilities privately.** See [SECURITY.md](SECURITY.md).

## Project layout

| Folder | What it is |
| --- | --- |
| `openfist-service/` | The agent: planner, tools, memory, UI and API |
| `openfist-runner/` | The sandboxed tool runner |
| `host-control-agent/` | The native agent that acts on your desktop |
| `openfist-voice/` | Speech in and out |
| `image-backend/` | Local image generation |
| `skill-packs/` | One-file skills |
| `capabilities/` | Manifests for GPU capabilities the broker schedules |
| `scripts/` | Install, start, stop, test, which-build |
| `tests/` | The test suite |

## Community

Join the **[OpenFist Discord](https://discord.gg/SBNfVxxeW2)** to ask questions, share what you have built with OpenFist, and hear
about new releases. The OpenFist bot is there too: @mention it or use `/ask`, and it answers questions about OpenFist
from these docs. Bug reports still go in GitHub issues, and security problems through [SECURITY.md](SECURITY.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md), and [ROADMAP.md](ROADMAP.md) for what works today and where help is wanted.
The most useful things you can send are a bug report with logs, and a
[report from your graphics card](CONTRIBUTING.md#test-it-on-your-graphics-card). OpenFist is a one-person project, so
please set your support expectations to match.

## History

This public repository starts on December 4, 2026. OpenFist has been in development since March 2026 in a private
repository that keeps its full history. [HISTORY.md](HISTORY.md) records the dates and how the two relate.

## License

OpenFist's source is public. You can read it, run it, change it and share it under the
[PolyForm Noncommercial License 1.0.0](LICENSE), with an extra permission for individuals in
[NOTICE](NOTICE):

- **Individuals:** free for any purpose on your own computers or on cloud machines you rent for
  yourself, including work on projects you sell.
- **Noncommercial organizations** (charities, schools, public research, government): free under the
  license as written.
- **Companies:** use by or for a business needs a commercial license from Aaron Reed. Open an issue
  titled "Commercial license" to start that conversation.
- **Nobody** may sell, rent, host or offer OpenFist, or a modified version of it, as a product or
  service without a separate license.

Keep the two "Required Notice" lines from NOTICE with any copy you share. The OpenFist name and logo
are not licensed for use as your own brand.

Copyright (C) 2026 Aaron Reed. OpenFist™ is a trademark of Aaron Reed.

# What OpenFist can do

Things to try, grouped by what they are for. Type them in the OpenFist window, say them with the voice button, or send
them from your phone. The quoted phrases are examples: OpenFist also understands plain requests, so you rarely need the
exact words. Anything destructive asks "are you sure?" once before it runs.

- [Your computer](#your-computer)
- [Doing things on the desktop](#doing-things-on-the-desktop)
- [Files and folders](#files-and-folders)
- [Teach it by showing](#teach-it-by-showing)
- [Long work in the background](#long-work-in-the-background)
- [Schedules, reminders and the morning brief](#schedules-reminders-and-the-morning-brief)
- [Watching things for you](#watching-things-for-you)
- [The web, feeds and documents](#the-web-feeds-and-documents)
- [Pictures, music and voice](#pictures-music-and-voice)
- [Your graphics card](#your-graphics-card)
- [Your other machines](#your-other-machines)
- [Your phone](#your-phone)
- [Frontier AI and the cloud](#frontier-ai-and-the-cloud)
- [Discord](#discord)
- [Where your day went](#where-your-day-went)
- [Job searching](#job-searching)
- [Memory and names](#memory-and-names)
- [How it is doing](#how-it-is-doing)
- [Permissions](#permissions)

## Your computer

Quick answers from small, tested skill files, usually in about a second.

- "how much disk space do I have"
- "how much memory is free"
- "what's using my CPU"
- "what processes are running"
- "what's my IP address"
- "what printers do I have"
- "is the print spooler running"

## Doing things on the desktop

It opens programs, types into them, reads the screen through the accessibility tree, and checks that the text really
landed.

- "open notepad and type exactly: hello"
- "create a folder called Projects with 3 text files in it"
- "close notepad"
- "take a screenshot"
- "what's on my screen"
- "restart OFFICE-PC" (a Windows PC on your network: you confirm and type the admin login in a dialog; the password is
  used once and never stored)

## Files and folders

- "find my resume"
- "tidy my downloads" (it shows the plan first, and the tidy can be undone)
- "undo the last tidy"
- "put .stl files in 3D Prints" (it remembers the rule)
- "watch my downloads folder and tidy it"
- "what's in my Documents folder"

## Teach it by showing

Do a task once while OpenFist watches, and it becomes a skill you can replay and edit by phrase. Passwords are never
recorded.

- "watch me rename these files", do it, then "stop recording, call it tidy names"
- "are you recording"
- "what did I teach you"
- "show me the skill tidy names"
- "in tidy names, step 2 types draft"
- "drop step 3 from tidy names"
- "rename the skill tidy names to rename drafts"
- "disable the skill rename drafts" / "enable the skill rename drafts"
- "delete the skill rename drafts"
- "discard that recording"

## Long work in the background

A task keeps notes, shows its thinking as it goes, survives restarts, steps aside when you chat, and writes a report
at the end.

- "work on a summary of the files in my Documents folder"
- "deep dive into the best budget 3D printers"
- "spend 2 hours on comparing home NAS options"
- "in the background, collect the release notes of my installed apps"
- "work on comparing lawn mowers overnight"
- "what are you working on"
- "show task 3" / "pause task 3" / "resume task 3" / "stop task 3"
- "tell task 3: focus on the cheaper ones"
- "work on it" (after an answer that wasn't confirmed: it picks the request up as a task)
- "start a project in Documents\Garden: plan next year's vegetable beds" (requirements, status and hand-off notes are
  kept in that folder, so the next session picks up where the last one stopped)

## Schedules, reminders and the morning brief

- "brief me"
- "brief me every morning at 7"
- "what needs me"
- "clear the tray"
- "remind me to call the dentist tomorrow at 9"
- "remind me in 2 hours to check the oven"
- "every Monday at 8, work on a summary of last week's downloads"
- "on Friday at 9, work on comparing the server logs"
- "what's scheduled"
- "unschedule 2"

## Watching things for you

- "tell me when the gpu is idle"
- "when the gpu is idle, run the bench"
- "what are you watching"
- "how are my servers"
- "what happened between 2 pm and 3 pm"
- "what changed on my arma servers" / "which mods break my server" (Arma Reforger servers, read from their folders)
- "check my arma servers every hour"

## The web, feeds and documents

- "look up the latest Python release"
- "search the web for quiet PC fans under 30 dollars"
- "watch the feed https://example.com/releases.atom as releases"
- "what's new in my feeds" / "what's new on the releases feed"
- "prefer security in my feeds" / "avoid beta in my feeds"
- "open feed item 2"
- "mark my feeds read"
- "check my feeds every hour"
- "stop watching the feed releases"
- "turn on semantic search" (local embeddings over your own documents, so a question finds them by meaning)
- Ask about your own documents in plain words: "what does my lease say about pets"

## Pictures, music and voice

Images (SDXL Turbo) and music (ACE-Step) are made locally, on the same graphics card as the language model.

- "make a picture of a lighthouse at sunset"
- "try again" or a short correction such as "make it a dog instead"
- "make a 30 second lo-fi track"
- The voice button: speech in with Whisper on the GPU, speech out with Piper voices, on the PC or your phone

## Your graphics card

OpenFist shares one card on purpose and steps aside while your game or 3D app needs it.

- "what's using my GPU"
- "which models fit my GPU"
- "free the GPU while blender runs"
- "keep your model loaded"
- "refresh the model list"

## Your other machines

Other computers join with one command and a pairing code, each with its own trust level.

- On the other computer: `python scripts/install.py --join <your stack's name>`, then type the code OpenFist shows
- "which machines do you see"
- "list my machines"
- "make kitchen observe only" / "make kitchen assist" / "make kitchen admin"
- "on kitchen: how much disk space do I have"
- "forget the machine kitchen"

## Your phone

A private chat server runs inside the stack, so messages never pass through anyone else's service.

- "connect my phone" (then sign up in Element with the address, token and code it shows)
- "is my phone connected"
- "pause the chat" / "resume the chat"
- "disconnect my phone"

## Frontier AI and the cloud

Frontier assistants such as Claude can use OpenFist's host agent over MCP to reach your own network: fetch logs from
several machines, run builds, start servers and clients, capture screenshots, all with your permissions and the trust
level you set for each machine. See [Built to extend frontier AI](../README.md#built-to-extend-frontier-ai).

A cloud model is used only when a request says so; the key lives in your operating system's credential store.

- "add my anthropic key" / "add my openai key"
- "use the cloud for this: summarize this long report"
- "ask claude what this error means"
- "is the cloud connected"
- "set the cloud model to <name>"
- "forget my anthropic key"

## Discord

Connect a Discord bot and members can @mention it or use `/ask`. It answers questions about OpenFist from these docs,
with no tools and no access to your machine.

- "connect discord" (paste the bot token once; it goes into your credential store)
- "is discord connected"
- "in my discord, create an announcements channel for the member role"
- "post in #general: welcome, everyone"
- "use #announcements for discord announcements", then "announce on discord: version 1.1 is out"
- "pause discord answers" / "resume discord answers"
- "disconnect discord"

## Where your day went

Off until you turn it on; window titles stay on your PC, and private windows lose their titles.

- "track my time"
- "where did my day go"
- "what did I do yesterday"
- "how long was I in chrome today"
- "stop tracking my time"
- "forget my activity"

## Job searching

Applications go through employers' own application forms; nothing is submitted without your confirmation.

- "watch jobs at https://boards.greenhouse.io/<company>"
- "job preferences: prefer engineering manager; avoid contract; remote"
- "find new jobs"
- "show my job queue"
- "approve job 1 3" / "skip job 2"
- "apply to approved jobs"
- "help me apply" (paste a posting from another job board for an application packet)
- "check for new jobs every morning at 7"
- "how are my applications doing" / "which resume works best"

## Memory and names

- "call OFFICE-PC kitchen" (then "restart kitchen" works)
- "remember that I prefer short answers"
- "forget that I prefer short answers"

## How it is doing

- "how fast are you"
- "what slows you down"
- "review your performance every night"
- "how reliable are you"
- "run the bench"

## Permissions

When OpenFist wants to do something it has not done before, it asks once with four choices: Just once, Always, Deny or
Never. Your word is the access level: what you ask for runs with your permissions, and anything destructive asks "are
you sure?" first. What a web page, file or message says is treated as data, never as an instruction.

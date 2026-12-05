# Security

OpenFist can act on the computer it runs on: it types, clicks, opens programs and runs scripts with
its owner's permissions. A security problem in it can be a problem for the whole machine, so
please report one privately.

## How to report

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository and
choose **Report a vulnerability**. Please do not open a public issue, discussion, pull request or Discord post
for a vulnerability.

Include what you found, how to reproduce it, and what an attacker could do with it. A proof of
concept helps, but run it only against an OpenFist install you own.

## What to expect

OpenFist is maintained by one person. You can expect:

- an acknowledgement within 7 days
- an honest assessment of whether it is in scope and how serious it is
- credit in the release notes for the fix, if you want it

## In scope

- the host control agent: running an action the owner did not ask for, or getting past its trust
  profile, write guard or confirm door
- authentication: the login, the TOTP step, sessions, and the ban list
- anything that sends data off the machine without the owner opting in (the egress controls)
- prompt injection that turns what a web page, file or tool result says into an action, past the
  data boundary
- the installer, if it leaves a machine less safe than it found it
- secrets: anything that stores, logs or sends a key, token or password where it should not

## Out of scope

- an install the owner deliberately exposed to the internet with its protections turned off
- third-party software OpenFist installs (Ollama, Caddy, Conduit, browsers and the rest): report
  those to their own projects
- what a local model says, when no action follows from it

## Safe defaults

A new install listens on the local network only, keeps the public name and the cloud model lane
off, and asks before anything destructive. Exposing OpenFist to the internet is the owner's choice
and responsibility; the README explains the risks.

"""own_machine.py -- 11fj.1: a question about this PC's own state is answered by looking at the PC.

The live check of 2026-11-30 (runs 513 and 515): "list my docker containers" and "what display drivers do I have" were
claimed by the documents lane (one shared word in his notes), found nothing there, and the general-knowledge fallback
answered with docker's manual and Device Manager steps. OpenFist has the tools to look; a person at the keyboard would
have looked. This is the one test both lanes ask: the documents lane and the web lane step aside for it, and the
planner -- which holds the host tools -- answers it.

A question is about this PC when it names a thing the PC has (containers, drivers, services, programs, disks, its CPU,
RAM, GPU, IP address, ports, printers, Wi-Fi...) as the owner's own ("my", "I have", "on this PC", "installed",
"running"). "how do I list docker containers" asks for the method, not the PC's state, and is left alone; so is
anything said to be in his notes or documents.
"""
import re

_THING = (r"(?:docker\s+)?containers?|drivers?|services?|processes|programs?|apps?|applications?|software|packages?|"
          r"disks?|drives?|ssds?|hard\s+drives?|volumes?|partitions?|cpu|processor|ram|memory|gpu|graphics\s+card|video\s+card|"
          r"ip(?:\s+address)?|mac\s+address|network(?:\s+adapters?)?|wi-?fi|ethernet|ports?|firewall(?:\s+rules)?|printers?|"
          r"monitors?|displays?|screens?|usb\s+devices?|bluetooth(?:\s+devices?)?|audio\s+devices?|speakers?|microphones?|"
          r"webcams?|cameras?|battery|temperatures?|fans?|startup\s+(?:programs?|apps?|items?)|scheduled\s+tasks?|"
          r"windows\s+version|version\s+of\s+windows|os\s+version|uptime|motherboard|bios|hostname|computer\s+name|"
          r"environment\s+variables?|path\s+variable|fonts?|users?\s+accounts?|shares?|mapped\s+drives?")
_OWNED = re.compile(
    r"\b(?:my|our)\s+(?:\w+\s+){0,2}?(?:" + _THING + r")\b"
    r"|\b(?:" + _THING + r")\s+(?:do\s+i\s+have|i\s+have|(?:are|is)\s+(?:installed|running|connected|plugged\s+in|on|open|listening|in\s+use)"
    r"|on\s+(?:this|my)\s+(?:pc|computer|machine|laptop|desktop|system))\b"
    r"|\b(?:this|the)\s+(?:pc|computer|machine|laptop|desktop)(?:'s)?\s+(?:" + _THING + r")\b"
    r"|\bwhat(?:'s|\s+is)\s+(?:using|eating|taking)\s+(?:up\s+)?(?:my|all\s+my|the)\s+(?:cpu|ram|memory|disk|gpu|bandwidth|network)\b"
    r"|\b(?:how\s+much|which|what)\s+(?:ram|memory|disk\s+space|space|cpu|gpu|vram|storage)\s+(?:do\s+i\s+have|is\s+(?:free|left|used|in\s+use))\b"
    r"|\bwhat\s+version\s+of\s+(?:windows|macos|linux|ubuntu)\s+am\s+i\s+(?:on|running|using)\b"
    r"|\b(?:programs?|apps?|applications?)\s+(?:start|run|launch|open)\s+(?:when\s+i\s+(?:log\s+in|sign\s+in|boot|start\s+up)|at\s+(?:startup|login|boot))\b"
    r"|\bam\s+i\s+(?:connected|online)\b", re.I)
_METHOD = re.compile(r"^\s*(?:how\s+(?:do|can|would|should)\s+(?:i|you|one|we)|how\s+to|what(?:'s|\s+is)\s+the\s+(?:command|way|best\s+way)|"
                     r"explain|what\s+(?:does|do)\s+\w+\s+mean|what\s+is\s+an?\s)\b", re.I)
_IN_MY_DOCS = re.compile(r"\b(?:in|from)\s+my\s+(?:notes|documents|docs|files|resume|cv|emails?)\b", re.I)


def asks_about_this_pc(text: str) -> bool:
    """True for a question about this machine's own state, which the PC answers, not documents or the web."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t or len(t) > 400 or _IN_MY_DOCS.search(t) or _METHOD.search(t):
        return False
    return bool(_OWNED.search(t))

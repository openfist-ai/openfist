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

10bm NL1 (REQUIREMENTS 11gk, "Openfist is not limited!"): on 2026-12-25 "List out the devices on this computer" was
answered "I do not have direct access to your local hardware" (runs 3188 and 3191) while the run's own preflight said the
host agent was reachable. So `false_limit` is the one test for such an answer, and it is asked at every door an answer
passes: the fast-path stage (the request then goes on to the planner and its tools), the agent loop's guard, the
verifier, the small-talk lane, and `last_word` in run_agent's build_response, which every return goes through.
"""
import re
from typing import Any, Dict, List, Optional

_THING = (r"(?:docker\s+)?containers?|drivers?|services?|processes|programs?|apps?|applications?|software|packages?|"
          r"disks?|drives?|ssds?|hard\s+drives?|volumes?|partitions?|cpu|processor|ram|memory|gpu|graphics\s+card|video\s+card|"
          r"ip(?:\s+address)?|mac\s+address|network(?:\s+adapters?)?|wi-?fi|ethernet|ports?|firewall(?:\s+rules)?|printers?|"
          r"monitors?|displays?|screens?|usb\s+devices?|bluetooth(?:\s+devices?)?|audio\s+devices?|speakers?|microphones?|"
          r"webcams?|cameras?|battery|temperatures?|fans?|startup\s+(?:programs?|apps?|items?)|scheduled\s+tasks?|"
          r"windows\s+version|version\s+of\s+windows|os\s+version|uptime|motherboard|bios|hostname|computer\s+name|"
          r"environment\s+variables?|path\s+variable|fonts?|users?\s+accounts?|shares?|mapped\s+drives?|"
          r"devices?|hardware|peripherals?|keyboards?|mouse|sound\s+card|headphones?|headset")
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


# 10bm NL1: the machine itself named ("on this computer", "does this PC have ..."), whatever the thing asked about is.
_THIS_PC = re.compile(
    r"\b(?:on|in|to|of|about|inside|with)\s+(?:this|my)\s+(?:pc|computer|machine|laptop)\b"
    r"|\b(?:is|does|has|can|did|why\s+is)\s+(?:this|my)\s+(?:pc|computer|machine|laptop)\b"
    r"|^\s*(?:what|which)\b[^.?!]{0,40}\b(?:installed|running|connected|plugged\s+in)(?:\s+(?:right\s+now|now|here|currently))?\s*[.?!]*$", re.I)
# ... but not his files (the file lanes read those), and not advice about the world ("the best antivirus for my PC").
_NOT_THE_PC = re.compile(r"\b(?:files?|documents?|docs|notes?|pdfs?|resumes?|photos?|pictures?|best|cheapest|recommend\w*|should\s+i|buy|price|cost|worth)\b", re.I)


def asks_about_this_pc(text: str) -> bool:
    """True for a question about this machine's own state, which the PC answers, not documents or the web."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    if not t or len(t) > 400 or _IN_MY_DOCS.search(t) or _METHOD.search(t):
        return False
    return bool(_OWNED.search(t)) or bool(_THIS_PC.search(t) and not _NOT_THE_PC.search(t))


# ------------------------------------------------------------------------------ 10bm NL1: the answer that claims a limit
_OWN = (r"(?:computers?|pc|machine|laptop|desktop|devices?|hardware|operating\s+system|os|systems?|file\s?system|files|folders|"
        r"apps|applications|programs|software|windows|screen|display|network|processes)")
_I_CANNOT = r"\bI(?:\s+am|'m)?\s+(?:cannot|can't|can\s+not|unable\s+to|not\s+able\s+to|do\s+not\s+have\s+the\s+ability\s+to|don't\s+have\s+the\s+ability\s+to)\s+"
# "I do not have direct access to your hardware": never true while the host agent answers
_NO_ACCESS = re.compile(r"\bI\s+(?:do\s+not|don't|lack)\s*(?:currently\s+)?(?:have\s+)?(?:any\s+)?(?:(?:direct|physical|live|real-time|remote)\s+){0,2}"
                        r"(?:access|visibility)\s+(?:to|into)\s+(?:your|this|the|any|local)\b[^.\n]{0,50}?\b" + _OWN + r"\b"
                        r"|\bas\s+an?\s+(?:AI|(?:large\s+)?language\s+model)\b[^.\n]{0,90}?\b(?:access|see|control|interact)\b[^.\n]{0,60}?\b" + _OWN + r"\b", re.I)
# "I cannot see your screen": true only when a tool was tried and failed
_CANNOT_REACH = re.compile(_I_CANNOT + r"(?:directly\s+|physically\s+|remotely\s+)?(?:access|see|view|check|inspect|list|read|control|interact\s+with|open|scan|detect|"
                           r"look\s+at|retrieve|determine|identify|monitor)\b[^.\n]{0,60}?\b(?:your|this)\s+(?:\w+\s+){0,2}?" + _OWN + r"\b", re.I)
_WRITES_FOR_HIM = re.compile(r"^\s*(?:please\s+)?(?:write|draft|compose|reply|respond|say|translate|rewrite|rephrase|proofread|quote|repeat)\b", re.I)


def host_reachable(trace: Optional[List[Dict[str, Any]]]) -> bool:
    """What this run's own preflight found: the host agent is on and answers."""
    for t in reversed(trace or []):
        if isinstance(t, dict) and t.get("action") == "capability_preflight":
            status = (t.get("result") or {}).get("capability_status") or {}
            return bool(status.get("host_control_enabled")) and bool(status.get("host_control_reachable"))
    return False


def _failed(call: Any) -> bool:
    """A failed call, however deep the runner wrapped the host's answer."""
    while isinstance(call, dict):
        if call.get("ok") is False:
            return True
        call = call.get("result")
    return False


def false_limit(text: str, goal: str = "", trace: Optional[List[Dict[str, Any]]] = None, reachable: Optional[bool] = None) -> bool:
    """The answer says OpenFist cannot reach his computer, and it can. "I cannot open your file" after a tool that
    really failed is an honest report and stands; text he asked to have written is his, not OpenFist's claim."""
    if not (host_reachable(trace) if reachable is None else reachable) or _WRITES_FOR_HIM.search(str(goal or "")):
        return False
    head = str(text or "")[:700].replace("\u2019", "'")
    if _NO_ACCESS.search(head):
        return True
    return bool(_CANNOT_REACH.search(head)) and not any(
        isinstance(t, dict) and t.get("action") == "run_tool" and _failed(t.get("tool_result")) for t in trace or [])


def from_the_model_alone(workflow: Optional[Dict[str, Any]]) -> bool:
    """A workflow whose answer a model wrote (not a picture, a script or an email it was asked to write)."""
    name = str((workflow or {}).get("workflow") or "")
    return not name.startswith(("artifact.", "browser.", "filesystem.")) and any(
        str(s.get("tool") or "").startswith("__llm") for s in (workflow or {}).get("steps") or [] if isinstance(s, dict))


LIMIT_CRITIQUE = ("the answer says OpenFist cannot reach this PC, and it can: the host tools are connected. Look with a tool "
                  "(pc_devices, installed_apps, process_list, window_list, screenshot, or run_script for anything else) and answer from what it returns")


def last_word(text: str, goal: str, trace: List[Dict[str, Any]], verdict: Optional[Dict[str, Any]] = None) -> str:
    """The last door: a false limit that outlived every retry is never sent; what was tried is said instead."""
    if not false_limit(text, goal, trace):
        return text
    used = list(dict.fromkeys(str(t.get("tool")) for t in trace if isinstance(t, dict) and t.get("action") == "run_tool" and t.get("tool")))
    trace.append({"step": len(trace) + 1, "action": "false_limit_gate", "response": str(text)[:400]})
    if isinstance(verdict, dict):
        verdict.update({"accepted": False, "completion_criteria_met": False, "source": "false_limit", "critique": LIMIT_CRITIQUE})
    return ("I did not get you an answer this time. I can reach this PC"
            + (f", and I tried {', '.join(used[:5])}, but" if used else ", but") + " I did not find what you asked for. Ask me again and I will try another way.")

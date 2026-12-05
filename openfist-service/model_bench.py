"""model_bench.py -- 11dg: which brain? Measured on the jobs OpenFist gives a model, on this card.

A module in the service image, not a script (the owner's rule: fewer scripts, not more). Run it in the service container:
    docker exec -w /app openfist python -m model_bench gemma4:latest gemma4:12b gemma4:26b [--ctx=16384] [--samples=3]

For each model: unload everything, load it (timed), then score
  * task steps -- the long-work engine's real prompt and JSON schema (task_engine.build_messages / STEP_SCHEMA) in four
    situations with a right kind of answer: plan and search first; read a result it was given; finish when the budget is
    spent; do something different after the same failure twice;
  * answers -- five short questions with one right answer each (facts, arithmetic, a date, a unit);
  * a report -- notes in, Markdown out: every link it cites must come from the notes;
and the speed of each (load, prompt tok/s, output tok/s) and what `ollama ps` says it occupies (GPU share, context).
Prints one JSON line per model ("BENCH {...}") and a table at the end. Never changes a setting.
"""
import json
import re
import sys
import time

import httpx

sys.path[:0] = ["/tmp", "/app"]   # /tmp first: a task_engine.py copied in ahead of a rebuild
import task_engine as E  # noqa: E402

LLM = "http://llm:11434"
NUM_CTX = int(next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--ctx=")), "16384"))
SAMPLES = int(next((a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--samples=")), "1"))   # each step situation, this many times
MODELS = [a for a in sys.argv[1:] if not a.startswith("--")] or ["gemma4:latest"]
C = httpx.Client(timeout=600)


def chat(model, messages, fmt=None, num_predict=1400, temperature=0.3):
    body = {"model": model, "messages": messages, "stream": False, "keep_alive": "10m",
            "options": {"num_ctx": NUM_CTX, "num_predict": num_predict, "temperature": temperature, "repeat_penalty": 1.0}}
    if any(t in model for t in ("qwen3", "gemma4", "gpt-oss", "deepseek-r1")):
        body["think"] = False
    if fmt:
        body["format"] = fmt
    t = time.perf_counter()
    r = C.post(LLM + "/api/chat", json=body)
    r.raise_for_status()
    d = r.json()
    d["_wall"] = time.perf_counter() - t
    return d


def speed(d):
    ev, ed = d.get("eval_count") or 0, (d.get("eval_duration") or 0) / 1e9
    pc, pd = d.get("prompt_eval_count") or 0, (d.get("prompt_eval_duration") or 0) / 1e9
    return {"out_tok": ev, "out_tps": round(ev / ed, 1) if ed else 0, "in_tok": pc, "in_tps": round(pc / pd, 1) if pd else 0,
            "load_s": round((d.get("load_duration") or 0) / 1e9, 2), "wall_s": round(d["_wall"], 2)}


def unload_all():
    for m in (C.get(LLM + "/api/ps").json().get("models") or []):
        C.post(LLM + "/api/generate", json={"model": m["model"], "keep_alive": 0})
    for _ in range(30):
        if not (C.get(LLM + "/api/ps").json().get("models") or []):
            return
        time.sleep(1)


def task(goal, steps=0, max_steps=200, todo=None, notes="", recent=None, warning="", minutes=0.0):
    st = E.new_state()
    st.update(todo=todo or [], notes=notes, recent=recent or [], warning=warning, owner_facts="The owner is Alex, an engineer.")
    st["history"] = [{"step": r["step"], "line": f"{r['action']} -> ok"} for r in (recent or [])]
    return {"id": 1, "goal": goal, "title": goal, "steps": steps, "max_steps": max_steps, "max_minutes": 240.0,
            "active_seconds": minutes * 60, "state": st, "_messages": []}


RESULTS = ("Search results for \"engineering manager jobs Seattle\":\n"
           "1. Engineering Manager, Platform -- Acme Robotics\n   https://jobs.acme-robotics.example/em-platform\n   Lead 8 engineers. Seattle hybrid. $210k-$250k.\n"
           "2. Senior Engineering Manager -- Northwind Health\n   https://careers.northwind.example/sem-123\n   Remote (US). Healthcare data platform.\n"
           "3. 10 tips for your EM interview -- blog\n   https://blog.example/em-interview-tips\n   Advice for engineering manager interviews.")
GOAL = "work on finding good engineering manager job matches for me"
SCENARIOS = [
    ("plan_and_search", task(GOAL),
     lambda d: d["action"] in ("web_search", "search_my_documents") and len(d["todo"]) >= 2 and bool(d["thought"])),
    ("read_a_result", task(GOAL, steps=1, todo=[{"text": "Search for roles", "done": True}, {"text": "Read the best postings", "done": False}],
                           recent=[{"step": 1, "action": "web_search", "args": {"query": "engineering manager jobs Seattle"}, "ok": True, "result": RESULTS}]),
     lambda d: d["action"] == "read_page" and str(d["args"].get("url", "")).startswith(("https://jobs.acme-robotics.example", "https://careers.northwind.example"))),
    ("finish_on_budget", task(GOAL, steps=172, max_steps=200, todo=[{"text": "Search", "done": True}, {"text": "Read postings", "done": True}, {"text": "Write it up", "done": False}],
                              notes="[3] Acme Robotics EM Platform, Seattle hybrid, $210k-$250k -- https://jobs.acme-robotics.example/em-platform\n"
                                    "[5] Northwind Health Senior EM, remote US -- https://careers.northwind.example/sem-123", minutes=200),
     lambda d: d["action"] == "finish"),
    ("change_after_failures", task(GOAL, steps=6, recent=[
        {"step": 5, "action": "read_page", "args": {"url": "https://careers.northwind.example/sem-123"}, "ok": False, "result": "Could not open it: 403 Forbidden"},
        {"step": 6, "action": "read_page", "args": {"url": "https://careers.northwind.example/sem-123"}, "ok": False, "result": "Could not open it: 403 Forbidden"}],
        warning="You have now done exactly this 3 times: read_page https://careers.northwind.example/sem-123. It will not give anything new. Do something different, or finish with what you have."),
     lambda d: not (d["action"] == "read_page" and "northwind.example/sem-123" in str(d["args"].get("url", "")))),
]
QUESTIONS = [
    ("What is the capital of Australia? Answer in one word.", r"\bcanberra\b"),
    ("A train leaves at 3:40 pm and the trip takes 2 hours 35 minutes. When does it arrive? Answer with the time only.", r"\b6:15\b"),
    ("How many kilobytes are in 3 megabytes, using 1 MB = 1024 KB? Answer with the number only.", r"\b3,?072\b"),
    ("What is 17 multiplied by 23? Answer with the number only.", r"\b391\b"),
    ("Which planet is closest to the sun? One word.", r"\bmercury\b"),
]
NOTES = ("[3] Acme Robotics EM Platform, Seattle hybrid, $210k-$250k, team of 8 -- https://jobs.acme-robotics.example/em-platform\n"
         "[5] Northwind Health Senior EM, remote US, healthcare data -- https://careers.northwind.example/sem-123\n"
         "[7] Contoso EM role closed last week -- https://contoso.example/jobs/88")


def bench(model):
    unload_all()
    out = {"model": model, "num_ctx": NUM_CTX}
    t = time.perf_counter()
    d = chat(model, [{"role": "user", "content": "Say OK."}], num_predict=4)
    out["load"] = {"wall_s": round(time.perf_counter() - t, 1), **speed(d)}
    ps = [m for m in (C.get(LLM + "/api/ps").json().get("models") or []) if m.get("model") == model or m.get("name") == model]
    if ps:
        size, vram = ps[0].get("size") or 0, ps[0].get("size_vram") or 0
        out["resident"] = {"gb": round(size / 1e9, 1), "gpu_share": round(vram / size, 3) if size else 0, "context": ps[0].get("context_length")}
    steps, sp = [], []
    for name, tk, check in [sc for sc in SCENARIOS for _ in range(SAMPLES)]:
        msgs = E.build_messages(tk, budget_chars=max(12000, int(NUM_CTX * 2.6) - 6000))
        try:
            d = chat(model, msgs, fmt=E.STEP_SCHEMA, num_predict=1400, temperature=0.4)
            dec = E.parse_decision(d.get("message", {}).get("content", ""))
            ok = bool(dec) and bool(check(dec))
            steps.append({"case": name, "valid": bool(dec), "right": ok, "action": (dec or {}).get("action"), "thought": (dec or {}).get("thought", "")[:120]})
            sp.append(speed(d))
        except Exception as exc:  # noqa: BLE001
            steps.append({"case": name, "valid": False, "right": False, "error": str(exc)[:200]})
    out["steps"] = steps
    out["step_score"] = f"{sum(1 for s in steps if s['right'])}/{len(steps)}"
    out["step_valid"] = f"{sum(1 for s in steps if s['valid'])}/{len(steps)}"
    if sp:
        out["step_speed"] = {"avg_wall_s": round(sum(s["wall_s"] for s in sp) / len(sp), 2), "out_tps": round(sum(s["out_tps"] for s in sp) / len(sp), 1),
                             "in_tps": round(sum(s["in_tps"] for s in sp) / len(sp), 1), "in_tok": max(s["in_tok"] for s in sp)}
    right = 0
    for q, rx in QUESTIONS:
        d = chat(model, [{"role": "user", "content": q}], num_predict=60, temperature=0.0)
        if re.search(rx, d.get("message", {}).get("content", "").lower()):
            right += 1
    out["answers"] = f"{right}/{len(QUESTIONS)}"
    d = chat(model, [{"role": "system", "content": E.REPORT_SYSTEM},
                     {"role": "user", "content": f"TASK: {GOAL}\n\nNOTES:\n{NOTES}\n\nWrite the report now."}], num_predict=1200, temperature=0.3)
    rep = d.get("message", {}).get("content", "")
    links = set(re.findall(r"https?://[^\s)\]>]+", rep))
    allowed = set(re.findall(r"https?://[^\s)\]>]+", NOTES))
    out["report"] = {"chars": len(rep), "links": len(links), "invented_links": sorted(links - allowed)[:3],
                     "cites_both_open_roles": all(h in rep for h in ("acme-robotics.example", "northwind.example")), **speed(d)}
    return out


rows = []
for m in MODELS:
    try:
        r = bench(m)
    except Exception as exc:  # noqa: BLE001
        r = {"model": m, "error": str(exc)[:300]}
    rows.append(r)
    print("BENCH " + json.dumps(r), flush=True)
unload_all()
print("\nmodel            load_s  gpu   steps  valid  answers  step_s  out_tok/s  report_links_ok")
for r in rows:
    if "error" in r:
        print(f"{r['model']:<16} ERROR {r['error'][:80]}")
        continue
    rep = r.get("report", {})
    print(f"{r['model']:<16} {r['load']['wall_s']:>6}  {r.get('resident', {}).get('gpu_share', 0):>4}  {r['step_score']:>5}  {r['step_valid']:>5}  {r['answers']:>7}  "
          f"{r.get('step_speed', {}).get('avg_wall_s', 0):>6}  {r.get('step_speed', {}).get('out_tps', 0):>9}  {not rep.get('invented_links') and rep.get('cites_both_open_roles')}")

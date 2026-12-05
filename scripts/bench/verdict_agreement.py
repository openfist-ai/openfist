#!/usr/bin/env python3
"""verdict_agreement.py -- P6 (REQUIREMENTS 11fj.3): does one log-probability verdict agree with three sampled votes?

Run INSIDE the service container (it imports the service's own prompt builders, so the prompts are the verifier's):

    Get-Content scripts\\bench\\verdict_agreement.py | docker exec -i openfist python - --limit 40

For each recorded run that the verifier voted on (agent_run_state), it rebuilds the verdict prompt, asks three votes
(temperature 0.7, a seed each, as the verifier does) and one call at temperature 0 with log-probabilities, and reports
how often the one call's verdict equals the majority, how often it equals the verdict recorded at the time, and the
seconds each way. The switch (OPENFIST_AGENT_VERDICT_MODE=logprob) goes on only at >= 95 % agreement.
"""
import argparse
import asyncio
import json
import sqlite3
import sys
import time

sys.path.insert(0, "/app")


async def main(limit: int) -> dict:
    import openfist_main as m  # noqa: PLC0415 -- the service's own builders, inside its container
    import verdict_logprob as v  # noqa: PLC0415
    db = str(m.get_memory_db_path())
    conn = sqlite3.connect(db)
    finals = {}
    for rid, entry in conn.execute("SELECT run_id, entry FROM agent_run_history"):
        try:
            e = json.loads(entry or "{}")
        except ValueError:
            continue
        finals[int(rid)] = str(e.get("final_response") or e.get("response") or "")
    cases = []
    for rid, payload in conn.execute("SELECT run_id, payload FROM agent_run_state ORDER BY run_id DESC"):
        d = json.loads(payload)
        for s in d.get("trace") or []:
            res = s.get("result") or {}
            if s.get("action") == "verify" and res.get("votes"):
                contract = d.get("request_intake_contract") or {}
                cases.append({"run": int(rid), "goal": d.get("goal") or "", "trace": d.get("trace") or [],
                              "criteria": contract.get("success_test") or "; ".join(contract.get("required_outputs") or []),
                              "final": finals.get(int(rid), ""), "recorded": "PASS" if res.get("accepted") else "FAIL",
                              "recorded_votes": res.get("votes")})
                break
        if len(cases) >= limit:
            break
    rules = ("You are a strict completion verifier for a desktop automation agent. "
             "Judge ONLY from the evidence in the trace (tool results, window titles, file contents, page text). "
             "A tool returning ok=true is not proof the goal is done; look for evidence that the requested end state exists. "
             "Claims in the final response that are not supported by trace evidence count against it.")
    model = m.get_model(None)
    rows, t_votes, t_one = [], 0.0, 0.0
    for c in cases:
        user = (f"Goal:\n{c['goal']}\n\nCompletion criteria:\n{c['criteria']}\n\nFinal response draft:\n{m.preview_text(c['final'], 1200)}\n\n"
                f"Trace evidence:\n{m.summarize_trace_for_verifier(c['trace'])}"
                "\n\nAnswer with exactly one word: PASS if the goal is achieved per the evidence, otherwise FAIL.")
        msgs = [{"role": "system", "content": rules}, {"role": "user", "content": user}]
        t = time.monotonic()
        votes = []
        for i in range(3):
            o = dict(m.llm_call_options("verdict"))
            o["seed"] = int(time.time_ns() % 1_000_000) + i * 7919
            data = await m.provider_chat(messages=msgs, model=model, options_override=o)
            votes.append(m.read_verdict_word(str((data.get("message") or {}).get("content") or "").upper()))
        t_votes += time.monotonic() - t
        majority = "PASS" if votes.count("PASS") > votes.count("FAIL") and votes.count("PASS") >= 2 else "FAIL"
        t = time.monotonic()
        one = await v.one_call(m.provider_chat, msgs, model, m.llm_call_options("verdict"))
        t_one += time.monotonic() - t
        rows.append({"run": c["run"], "votes": votes, "majority": majority, "one": one, "recorded": c["recorded"]})
    agree = [r for r in rows if r["one"] and r["one"]["vote"] == r["majority"]]
    agree_rec = [r for r in rows if r["one"] and r["one"]["vote"] == r["recorded"]]
    maj_rec = [r for r in rows if r["majority"] == r["recorded"]]
    n = len(rows) or 1
    return {"runs": len(rows), "model": model, "one_vs_majority": round(len(agree) / n, 3), "one_vs_recorded": round(len(agree_rec) / n, 3),
            "majority_vs_recorded": round(len(maj_rec) / n, 3), "unreadable_one": sum(1 for r in rows if not r["one"]),
            "seconds_three_votes": round(t_votes / n, 2), "seconds_one_call": round(t_one / n, 2),
            "disagreements": [r for r in rows if not r["one"] or r["one"]["vote"] != r["majority"]][:12]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=40)
    a = ap.parse_args()
    print(json.dumps(asyncio.run(main(a.limit)), indent=1, default=str))

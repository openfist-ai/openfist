"""11bt -- "Train yourself on all of the data at: C:\\Users\\alex\\Documents\\Job_Search\\".

Not fine-tuning: the folder's documents (PDF, DOCX, text) are read on the host, their text is
indexed by source path, and later questions are answered FROM them with the file named. The RAG
store existed but took only text uploads and the agent loop never consulted it. In the run that
prompted this (2026-09-18 20:17) the planner reached for file_search with no query, was refused,
and then told the owner "A copy has been sent to you" -- a fabricated completion the gate scored
0/2 yet still showed. That claim is removed now, not annotated.
"""
import asyncio
import json
import base64
import io
import sqlite3
import sqlite_conn
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import openfist_main as mod  # noqa: E402
import document_knowledge as dk  # noqa: E402

SOURCE = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
AGENT_SRC = io.open(REPO / "host-control-agent" / "host_control_main.py", encoding="utf-8").read()
TOOLS = {"browser_session_open", "browser_navigate", "browser_extract", "browser_close", "file_search", "file_fetch"}
GOAL = "Train yourself on all of the data at: C:\\Users\\alex\\Documents\\Job_Search\\"


def route(goal, tools=TOOLS):
    return mod.compile_host_fast_path_workflow(goal, host_tools_set=set(tools), capability_preflight={"blocked": False}) or {}


# --------------------------------------------------------------------------- the sentence

@pytest.mark.parametrize("goal,folder", [
    (GOAL, "C:\\Users\\alex\\Documents\\Job_Search\\"),
    ("learn from my documents folder", "documents"),
    ("ingest 'Job_Search'", "Job_Search"),
    ("index C:\\Users\\alex\\Documents\\notes", "C:\\Users\\alex\\Documents\\notes"),
    ("please read and remember everything in /Users/alex/Documents/plans", "/Users/alex/Documents/plans"),
])
def test_learn_requests_are_recognised_and_the_folder_is_parsed(goal, folder):
    assert dk.goal_asks_to_learn_folder(goal), goal
    assert dk.parse_learn_request(goal)["folder"] == folder


@pytest.mark.parametrize("goal", ["what did I claim at Contoso?", "train a model on the data", "find my resume pdf in documents",
                                  "open notepad", "Show me a binary search tree in python"])
def test_other_goals_are_not_learn_requests(goal):
    assert not dk.goal_asks_to_learn_folder(goal), goal


def test_the_workflow_lists_the_folder_then_ingests():
    wf = route(GOAL)
    assert wf.get("workflow") == "knowledge.learn_folder" and wf["evidence"] == "captured"
    assert [s["tool"] for s in wf["steps"]] == ["file_search", "__ingest_documents__"]
    args = wf["steps"][0]["args"]
    assert args["query"] == "" and args["roots"] == ["C:\\Users\\alex\\Documents\\Job_Search\\"]
    assert "pdf" in args["extensions"] and "docx" in args["extensions"] and args["max_results"] == 2000
    assert wf["steps"][1]["when"] == {"context_present": "file_search.matches"}
    assert "knowledge.learn_folder" in mod.HOST_WORKFLOW_REGISTRY


def test_without_the_host_tools_it_goes_to_the_planner_not_the_web():
    assert route(GOAL, tools=TOOLS - {"file_fetch"}) == {}
    assert mod.extract_generic_web_search_query(GOAL) is None


def test_learn_beats_find_for_learn_from_my_documents():
    assert route("learn from my documents").get("workflow") == "knowledge.learn_folder"


# --------------------------------------------------------------------------- the text

def _pdf_bytes(text: str) -> bytes:
    """A minimal one-page PDF written by hand (no reportlab on the box that runs the hook)."""
    safe = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({safe}) Tj ET".encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def _docx_bytes(paragraphs, table=None) -> bytes:
    _docx = pytest.importorskip("docx", reason="python-docx is a service dependency; not installed here")
    d = _docx.Document()
    for p in paragraphs:
        d.add_paragraph(p)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for i, row in enumerate(table):
            for j, cell in enumerate(row):
                t.cell(i, j).text = cell
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def test_pdf_text_is_extracted():
    pytest.importorskip("pypdf", reason="pypdf is a service dependency; not installed here")
    text, note = dk.extract_text("Alex_Doe_SDM.pdf", _pdf_bytes("Software Development Manager at Contoso Cloud"))
    assert note == "" and "Contoso Cloud" in text


def test_docx_text_and_tables_are_extracted():
    text, note = dk.extract_text("cover.docx", _docx_bytes(["Dear hiring manager", "I led NWA."], [["Role", "SDM"], ["Team", "12"]]))
    assert note == "" and "I led NWA." in text and "Role | SDM" in text


def test_text_files_and_unsupported_files():
    assert dk.extract_text("notes.md", "# Plan\nship it".encode())[0].startswith("# Plan")
    assert dk.extract_text("page.html", b"<p>hello <b>world</b></p>")[0].strip().split() == ["hello", "world"]
    assert "not a supported" in dk.extract_text("photo.jpg", b"\xff\xd8")[1]
    assert "over the" in dk.extract_text("big.txt", b"x" * (dk.MAX_DOCUMENT_BYTES + 1))[1]
    if dk.PdfReader is not None:
        assert "no extractable text" in dk.extract_text("blank.pdf", _pdf_bytes(""))[1]
    else:
        assert "pypdf is not installed" in dk.extract_text("blank.pdf", _pdf_bytes(""))[1]


def test_chunks_overlap_and_cover_everything():
    words = [f"w{i}" for i in range(1000)]
    chunks = dk.chunk_text(" ".join(words))
    assert chunks[0].split()[0] == "w0" and chunks[-1].split()[-1] == "w999"
    assert chunks[1].split()[0] == f"w{dk.CHUNK_WORDS - dk.CHUNK_OVERLAP}"


# --------------------------------------------------------------------------- the store

def test_indexing_is_keyed_by_source_path_so_relearning_replaces(tmp_path):
    db = tmp_path / "openfist.db"
    dk.index_document(db, "C:\\x\\a.pdf", "a.pdf", "first version about Contoso")
    dk.index_document(db, "C:\\x\\a.pdf", "a.pdf", "second version about Initech")
    dk.index_document(db, "C:\\x\\b.pdf", "b.pdf", "unrelated")
    with sqlite_conn.connect(db) as conn:
        assert conn.execute("select count(*) from rag_documents").fetchone()[0] == 2
        assert conn.execute("select count(*) from rag_fts").fetchone()[0] == 2
    assert [h["filename"] for h in dk.search_documents(db, "who did I work for at Initech?")] == ["a.pdf"]
    assert dk.search_documents(db, "what about Contoso?") == [], "the old text is gone"


def test_search_returns_nothing_for_an_empty_store_or_stop_words_only(tmp_path):
    db = tmp_path / "openfist.db"
    assert dk.search_documents(db, "what did I do?") == []
    dk.index_document(db, "p", "a.txt", "some text here")
    assert dk.search_documents(db, "what is it?") == []
    assert dk.documents_context_for(db, "what is it?") == ""


def test_the_prompt_context_names_the_file(tmp_path):
    db = tmp_path / "openfist.db"
    dk.index_document(db, "C:\\x\\Alex_Doe_SDM.pdf", "Alex_Doe_SDM.pdf", "Led the Northwind Analytics platform at Contoso.")
    ctx = dk.documents_context_for(db, "what did I lead at Contoso?")
    assert ctx.startswith("[Alex_Doe_SDM.pdf]") and "Northwind" in ctx


# --------------------------------------------------------------------------- questions are answered from the documents

def test_a_question_the_documents_answer_is_synthesised_from_them(tmp_path, monkeypatch):
    db = tmp_path / "openfist.db"
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(db))
    dk.index_document(db, "C:\\x\\Alex_Doe_SDM.pdf", "Alex_Doe_SDM.pdf", "Software Development Manager, Contoso Cloud, led NWA.")
    wf = route("what did I do at Contoso?", tools=TOOLS)
    assert wf.get("workflow") == "llm.knowledge_synthesis" and wf["inputs"].get("documents") is True
    prompt = wf["steps"][0]["args"]["prompt"]
    assert "ONLY the owner's documents" in prompt and "[Alex_Doe_SDM.pdf]" in prompt and "led NWA" in prompt


def test_an_order_is_never_hijacked_by_a_matching_chunk(tmp_path, monkeypatch):
    db = tmp_path / "openfist.db"
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(db))
    dk.index_document(db, "C:\\x\\notes.txt", "notes.txt", "open notepad and type the Contoso summary")
    assert route("open notepad and type hello", tools=TOOLS).get("workflow", "") != "llm.knowledge_synthesis"
    assert not mod.goal_is_document_question("open notepad and type hello")
    assert not mod.goal_is_document_question("find my resume pdf in documents")
    assert mod.goal_is_document_question("what did I do at Contoso?")
    assert mod.goal_is_document_question("summarize my resume")


def test_the_step_prompt_carries_document_passages():
    assert "Owner's documents (indexed; cite the file in brackets):" in SOURCE
    idx = SOURCE.index("_documents_block = documents_context_for(get_memory_db_path(), goal")
    assert idx < SOURCE.index('+ (f"{_knowledge_block}\\n\\n" if _knowledge_block else "")')


# --------------------------------------------------------------------------- the ingest step

def test_ingest_fetches_each_listing_entry_and_indexes_the_text(tmp_path):
    db = tmp_path / "openfist.db"
    # Text types only, so this runs wherever the hook runs; the readers have their own tests above.
    files = {"C:\\d\\a.txt": b"Contoso resume text", "C:\\d\\b.md": b"# Initech cover letter",
             "C:\\d\\c.jpg": b"\xff\xd8", "C:\\d\\gone.txt": None}

    async def execute_tool(tool, args, timeout_seconds):
        data = files.get(args["path"])
        if data is None:
            return {"ok": False, "error": "file_fetch target does not exist"}
        return {"ok": True, "result": {"result": {"ok": True, "name": args["path"].rsplit("\\", 1)[-1], "bytes": len(data),
                                                  "mime_type": "application/octet-stream", "content_base64": base64.b64encode(data).decode()}}}

    listing = {"matches": [{"path": p, "name": p.rsplit("\\", 1)[-1]} for p in files]}
    out = asyncio.run(dk.ingest_matches(listing, execute_tool=execute_tool, unwrap=mod.unwrap_runner_tool_payload,
                                        db_path=db, now_iso="2026-09-18T20:00:00", describe_error=lambda w, e: f"{w}: {e}"))
    assert [d["name"] for d in out["indexed"]] == ["a.txt", "b.md"]
    assert {s["name"]: s["reason"] for s in out["skipped"]}["c.jpg"].startswith("skipped:")
    assert "does not exist" in {s["name"]: s["reason"] for s in out["skipped"]}["gone.txt"]
    assert [h["filename"] for h in dk.search_documents(db, "Initech cover letter")] == ["b.md"]


def test_the_answer_lists_what_was_learned_and_what_was_skipped():
    wf = route(GOAL)
    ctx = {"file_search": {"matches": [{"path": "x"}], "truncated": False},
           "ingest": {"indexed": [{"name": "a.pdf", "chunks": 3, "chars": 4000}], "skipped": [{"name": "c.jpg", "reason": "skipped: .jpg is not a supported document type"}]}}
    text = dk.render_learn_answer(wf, ctx)
    assert "Learned 1 document" in text and "a.pdf" in text and "Skipped 1" in text and "c.jpg" in text
    empty = dk.render_learn_answer(wf, {"file_search": {"matches": []}})
    assert "Nothing to learn" in empty


def test_the_rag_upload_endpoint_uses_the_same_store_and_reads_pdfs():
    idx = SOURCE.index("async def rag_ingest(")
    body = SOURCE[idx:idx + 1500]
    assert "extract_document_text(name, content)" in body and "index_document(db_path, f\"upload:{name}\"" in body
    assert "TEXT_EXTENSIONS" not in body, "the text-only list is gone; PDF and DOCX upload too"
    assert "search_documents(get_memory_db_path(), query, top_k=top_k)" in SOURCE


# --------------------------------------------------------------------------- the host lists a folder

def test_file_search_lists_a_whole_folder_when_one_is_named_and_refuses_one_outside():
    assert "explicit_folder = bool(explicit_paths)" in AGENT_SRC          # 10aw: the named folders, through the path door
    assert "if not words and not explicit_folder:" in AGENT_SRC
    assert "outside the readable roots" in AGENT_SRC
    assert "max(1, min(int(args.get(\"max_results\") or 20), 2000))" in AGENT_SRC


def test_the_service_image_installs_the_readers():
    req = io.open(REPO / "openfist-service" / "requirements.txt", encoding="utf-8").read()
    assert "pypdf" in req and "python-docx" in req
    assert "COPY document_knowledge.py /app/document_knowledge.py" in io.open(REPO / "openfist-service" / "Dockerfile", encoding="utf-8").read()


# --------------------------------------------------------------------------- a refuted claim is removed

def test_a_refuted_completion_claim_is_removed_not_annotated():
    assert mod._CLAIMED_DONE_RE.search("The resume has been successfully located. A copy has been sent to you.")
    assert not mod._CLAIMED_DONE_RE.search("I could not find that file.")
    idx = SOURCE.index("if _artifact_gaps:\n            # 11bt")
    block = SOURCE[idx:idx + 700]
    assert 'if _CLAIMED_DONE_RE.search(final_response or ""):' in block
    assert 'final_response = ("I did not complete that. "' in block
    assert '"action": "claim_removed"' in block


def test_relearning_skips_files_that_have_not_changed(tmp_path):
    # 505 files in Job_Search: learning it again must not mean 505 fetches again.
    db = tmp_path / "openfist.db"
    fetches = []

    async def execute_tool(tool, args, timeout_seconds):
        fetches.append(args["path"])
        return {"ok": True, "result": {"result": {"ok": True, "name": "a.txt", "bytes": 5, "content_base64": base64.b64encode(b"hello").decode()}}}

    listing = {"matches": [{"path": "C:\\d\\a.txt", "name": "a.txt", "modified": "2026-09-01T10:00:00", "bytes": 5}]}
    kw = dict(execute_tool=execute_tool, unwrap=mod.unwrap_runner_tool_payload, db_path=db, now_iso="t", describe_error=lambda w, e: str(e))
    first = asyncio.run(dk.ingest_matches(listing, **kw))
    second = asyncio.run(dk.ingest_matches(listing, **kw))
    assert len(first["indexed"]) == 1 and second["indexed"] == [] and len(second["unchanged"]) == 1
    assert len(fetches) == 1, "the unchanged file was not fetched again"
    listing["matches"][0]["modified"] = "2026-09-02T10:00:00"
    third = asyncio.run(dk.ingest_matches(listing, **kw))
    assert len(third["indexed"]) == 1 and len(fetches) == 2, "a changed file is re-read"
    assert "already known and unchanged" in dk.render_learn_answer({"inputs": {"folder": "x"}}, {"file_search": {"matches": [1]}, "ingest": second})


# --------------------------------------------------------------------------- 11bt.1: the first question

def test_remind_me_is_a_question_the_documents_may_answer():
    # "Remind me how my last interview with globex went" has no wh-word and no question mark;
    # it went to the planner, which invented https://www.globex.example/interviews.
    for goal in ("Remind me how my last interview with globex went", "recall what Chad said in the recruiter screen",
                 "do you remember my Kafka system design notes", "what do you know about the Blue Origin loop",
                 "pull up the STAR stories from my notes"):
        assert mod.goal_is_document_question(goal), goal


def test_rare_words_and_folder_names_outrank_common_ones(tmp_path):
    db = tmp_path / "openfist.db"
    for i in range(6):
        dk.index_document(db, f"C:\\d\\Templates\\loop{i}.txt", f"loop{i}.txt", "interview interview interview questions template " * 20)
    dk.index_document(db, "C:\\d\\Globex\\1Interview - recruiter.md", "1Interview - recruiter.md", "Notes from the recruiter screen; went well, next round with the HM.")
    hits = dk.search_documents(db, "Remind me how my last interview with globex went", top_k=3)
    assert hits[0]["filename"] == "1Interview - recruiter.md", [h["filename"] for h in hits]
    assert hits[0]["covered"] == 2, "interview in the text + globex in the folder name"


def test_an_invented_url_is_removed_and_counted_as_a_gap():
    import local_files as lf
    answer = "The details are stored in the browser session at https://www.globex.example/interviews. See also https://docs.example.org/x."
    trace = [{"action": "run_tool", "tool": "browser_navigate", "args": {"url": "https://docs.example.org/x"}}]
    cleaned, gap, urls = lf.url_gate(answer, json.dumps(trace) + " Remind me how my last interview with globex went")
    assert urls == ["https://www.globex.example/interviews"]
    assert "[URL removed: not from this run]" in cleaned and "https://docs.example.org/x" in cleaned
    assert "globex.example" in gap
    assert lf.url_gate("no links here", "")[1] == ""


def test_the_gates_run_in_order_and_are_exempt_for_captured_fast_paths():
    import response_gates as rg
    trace = []
    calls = []
    out, gaps = rg.apply_response_gates("See https://made.up/x", goal="what is it", goal_type="information_lookup", trace=trace,
                                        recent_turns=[], fast_path_used=False, step_for=lambda: 1, metric=lambda n, v: calls.append(n))
    assert [g[:12] for g in gaps] == ["the lookup c", "the answer c"], gaps
    assert "[URL removed" in out and [t["action"] for t in trace] == ["evidence_gate", "url_gate"]
    out, gaps = rg.apply_response_gates("See https://made.up/x", goal="what is it", goal_type="information_lookup", trace=[],
                                        recent_turns=[], fast_path_used=True, fast_path_is_pure_recall=True, step_for=lambda: 1, metric=lambda n, v: None)
    assert gaps == [] and "made.up" in out, "pure recall may cite what it knows"


def test_an_empty_file_is_reported_as_empty(tmp_path):
    # Alex_Doe_Cover_Letter_Stripe.pdf is 0 bytes on disk; "file_fetch failed" was the wrong story.
    async def execute_tool(tool, args, timeout_seconds):
        return {"ok": True, "result": {"result": {"ok": True, "name": "x.pdf", "bytes": 0, "mime_type": "application/pdf", "content_base64": ""}}}
    out = asyncio.run(dk.ingest_matches({"matches": [{"path": "C:\\d\\x.pdf", "name": "x.pdf"}]}, execute_tool=execute_tool,
                                        unwrap=mod.unwrap_runner_tool_payload, db_path=tmp_path / "o.db", now_iso="t", describe_error=lambda w, e: str(e)))
    assert out["skipped"][0]["reason"] == "skipped: empty file (0 bytes)"


def test_an_index_format_change_re_reads_old_documents(tmp_path):
    db = tmp_path / "openfist.db"
    dk.index_document(db, "C:\\d\\a.txt", "a.txt", "hello", modified="m", size=5)
    assert dk.document_is_current(db, "C:\\d\\a.txt", "m", 5)
    with sqlite_conn.connect(db) as conn:
        conn.execute("UPDATE rag_documents SET metadata_json = json_set(metadata_json, '$.index_version', 1)")
    assert not dk.document_is_current(db, "C:\\d\\a.txt", "m", 5), "an older index format is re-read"


# --------------------------------------------------------------------------- 11bt.2: the second attempt

def test_earlier_answers_never_reach_the_document_prompt(tmp_path, monkeypatch):
    # 22:24: routed correctly, documents attached -- and the model copied the previous wrong
    # answer straight out of the "Recent conversation" block, invented URL and all.
    db = tmp_path / "openfist.db"
    monkeypatch.setenv("OPENFIST_MEMORY_DB", str(db))
    dk.index_document(db, "C:\\x\\Globex\\1Interview - recruiter.md", "1Interview - recruiter.md", "Recruiter screen with Chad went well.")
    turns = [{"role": "user", "content": "Train yourself on my documents"},
             {"role": "assistant", "content": "The last interview was at https://www.globex.example/interviews."},
             {"role": "user", "content": "Remind me how my last interview with globex went"}]
    wf = mod.compile_host_fast_path_workflow("Remind me how my last interview with globex went", host_tools_set=set(TOOLS),
                                             capability_preflight={"blocked": False}, recent_turns=turns)
    prompt = wf["steps"][0]["args"]["prompt"]
    assert "globex.example/interviews" not in prompt
    assert "Earlier questions in this chat" in prompt and "Train yourself on my documents" in prompt
    assert "Earlier answers in this chat are NOT sources" in prompt
    assert prompt.index("Earlier questions") < prompt.index("DOCUMENTS:") < prompt.index("QUESTION:")


def test_a_question_word_in_the_file_name_outranks_a_body_that_repeats_it(tmp_path):
    db = tmp_path / "openfist.db"
    dk.index_document(db, "C:\\d\\Globex\\!background - role.md", "!background - role.md", "interview " * 40 + "Globex job description")
    dk.index_document(db, "C:\\d\\Globex\\1Interview - recruiter.md", "1Interview - recruiter.md", "Chad said the loop is next week.")
    hits = dk.search_documents(db, "Remind me how my last interview with globex went", top_k=2)
    assert hits[0]["filename"] == "1Interview - recruiter.md" and hits[0]["in_name"] == 1


def test_the_url_gate_runs_on_document_backed_answers_but_not_pure_recall():
    import response_gates as rg
    prev = [{"role": "assistant", "content": "see https://www.globex.example/interviews"}, {"role": "user", "content": "how did it go"}]
    trace = [{"action": "llm_generate", "prompt": "DOCUMENTS: [notes.md] https://jobs.ashbyhq.com/globex-aerospace/123 JD ..."}]
    out, gaps = rg.apply_response_gates("It was at https://www.globex.example/interviews (JD: https://jobs.ashbyhq.com/globex-aerospace/123)",
                                        goal="how did it go", goal_type="general", trace=trace, recent_turns=prev,
                                        fast_path_used=True, fast_path_is_pure_recall=False, step_for=lambda: 1, metric=lambda n, v: None)
    assert "[URL removed: not from this run]" in out and "ashbyhq.com" in out, "the documents' own URL survives; the earlier answer's does not"
    assert gaps and "globex.example" in gaps[0]
    out, gaps = rg.apply_response_gates("see https://docs.python.org/3/", goal="how do I use asyncio", goal_type="general", trace=[],
                                        recent_turns=[], fast_path_used=True, fast_path_is_pure_recall=True, step_for=lambda: 1, metric=lambda n, v: None)
    assert gaps == [] and "docs.python.org" in out


def test_run_agent_tells_the_gates_which_fast_path_ran():
    assert 'fast_path_is_pure_recall=bool(host_fast_path_workflow) and host_fast_path_workflow.get("workflow") == "llm.knowledge_synthesis" and not' in SOURCE


# --------------------------------------------------------------------------- 11ce.3: the documents answer only what is theirs
def _big_corpus(db):
    """200 chunks of everyday words; one rare file about Globex."""
    for i in range(200):
        dk.index_document(db, f"C:\\d\\jd{i}.txt", f"jd{i}.txt",
                          f"Today the programs running on the team are hiring. Kubernetes and Python experience. Interview round {i}. " * 3)
    dk.index_document(db, "C:\\d\\Globex\\notes.md", "notes.md", "Globex recruiter screen went well; next round with the hiring manager.")
    dk.index_document(db, "C:\\d\\Alex_Doe_SDM.pdf", "Alex_Doe_SDM.pdf", "Led Northwind Analytics at Contoso; Kubernetes, Python, Go.")


def test_small_talk_and_system_questions_are_not_the_documents_to_answer(tmp_path):
    db = tmp_path / "m.db"
    _big_corpus(db)
    assert dk.search_documents(db, "hi there, how are you today?")                      # the OR query finds "today" everywhere...
    assert dk.documents_context_for(db, "hi there, how are you today?") == ""             # ...but the lane does not claim it
    assert dk.documents_context_for(db, "which programs are running right now") == ""
    assert dk.distinctive_terms(db, "which programs are running right now") == []


def test_a_distinctive_word_or_naming_the_documents_lets_them_answer(tmp_path):
    db = tmp_path / "m.db"
    _big_corpus(db)
    assert dk.distinctive_terms(db, "how did my interview with globex go") == ["globex"]
    assert "notes.md" in dk.documents_context_for(db, "how did my interview with globex go")
    assert "Kubernetes" in dk.documents_context_for(db, "what does my resume say about kubernetes")   # names the documents: common words suffice
    assert dk.documents_context_for(db, "does kubernetes experience matter") == ""                     # common word, no naming: not theirs


def test_a_small_index_treats_every_word_as_distinctive(tmp_path):
    db = tmp_path / "m.db"
    dk.index_document(db, "C:\\x\\a.pdf", "a.pdf", "Led the platform at Contoso.")
    assert dk.distinctive_terms(db, "what did I lead at Contoso?") == ["lead", "contoso"] or "contoso" in dk.distinctive_terms(db, "what did I lead at Contoso?")
    assert "Contoso" in dk.documents_context_for(db, "what did I lead at Contoso?")

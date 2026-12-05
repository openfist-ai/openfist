"""11fj.11 -- wishlist S11: every model by its digest; a model whose weights changed under the same name is said so."""
import asyncio
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "openfist-service"))
import model_pins as M  # noqa: E402

MAIN = io.open(REPO / "openfist-service" / "openfist_main.py", encoding="utf-8").read()
TAGS = [{"name": "gemma4:26b", "digest": "a" * 64, "size": 18_700_000_000}, {"name": "qwen3:4b", "digest": "b" * 64, "size": 2_500_000_000}]


def test_the_first_look_pins_then_a_changed_model_is_named(tmp_path):
    db = str(tmp_path / "m.db")
    first = M.compare(db, TAGS)
    assert first.get("first") and M.render(first).startswith("I pinned your 2 model(s)")
    later = [dict(TAGS[0], digest="c" * 64), {"name": "llama9:70b", "digest": "d" * 64}]
    r = M.compare(db, later)
    assert [c["name"] for c in r["changed"]] == ["gemma4:26b"] and r["changed"][0]["was"] == "a" * 12
    assert [n["name"] for n in r["new"]] == ["llama9:70b"] and [g["name"] for g in r["gone"]] == ["qwen3:4b"]
    text = M.render(r)
    assert "Changed under the same name" in text and "gemma4:26b (was aaaaaaaaaaaa, now cccccccccccc)" in text and "pin my models" in text
    M.pin(db, later, "owner", replace=True)
    assert M.render(M.compare(db, later)) == "All 2 model(s) are exactly the ones pinned."


def test_a_pull_through_openfist_pins_what_it_pulled(tmp_path):
    db = str(tmp_path / "m.db")
    M.after_pull(db, "qwen3:4b", TAGS)
    assert list(M.pins(db)) == ["qwen3:4b"] and M.pins(db)["qwen3:4b"]["how"] == "pulled"


def test_the_words_and_the_step(tmp_path):
    assert M.compile_pins("check my models", set())["inputs"] == {"op": "check"}
    assert M.compile_pins("have my models changed?", set()) and M.compile_pins("pin my models", set())["inputs"] == {"op": "pin"}
    assert M.compile_pins("check my email", set()) is None

    async def tags():
        return TAGS
    M.configure(tags)

    class Ports:
        db_path = str(tmp_path / "m.db")
    out = asyncio.run(M.run_step({"args": {"op": "check"}}, {}, run_id="1", ports=Ports()))
    assert out["ok"] and out["summary"].startswith("I pinned your 2 model(s)")
    assert "model_pins.after_pull(get_memory_db_path(), name, await _ollama_tags())" in MAIN and '"__model_pins__": model_pins.run_step' in MAIN

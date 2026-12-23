"""10bh LU5 (e2) (REQUIREMENTS 11gf): the PowerPoint presentation that is open now, read and added to.

Measured 2026-12-22 on a real PowerPoint: read in 0.03 s, a slide added in 0.08 s, each change one Ctrl+Z, closed as it always did.
Here on fakes with the same properties: no Office, no window, no model."""
import asyncio
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for part in ("host-control-agent", "openfist-service", "scripts/bench"):
    sys.path.insert(0, str(ROOT / part))

import ledger  # noqa: E402
import office_docs as D  # noqa: E402
import office_edit as E  # noqa: E402
import office_files as O  # noqa: E402
import office_live as L  # noqa: E402
import run_bench as RB  # noqa: E402
import task_gen  # noqa: E402

PREPUSH_SCANS = ("host-control-agent/*.py", "openfist-service/*.py")
P = "the presentation I have open"
TOOLS = {"office_open", "office_edit"}


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Items(list):
    @property
    def Count(self):
        return len(self)

    def Item(self, i):
        if not 1 <= i <= len(self):
            raise IndexError(i)
        return self[i - 1]


class Range:
    def __init__(self, text=""):
        self.Text = text

    def Replace(self, find, new, after, _case, _whole):
        at = self.Text.lower().find(find.lower(), after)
        if at < 0:
            return None
        self.Text = self.Text[:at] + new + self.Text[at + len(find):]
        return Obj(Start=at + 1, Length=len(new))


def shape(text="", kind=None, **kw):
    """A text box, or a placeholder of that kind."""
    return Obj(**{"Type": 14 if kind else 17, "HasTable": 0, "HasTextFrame": -1, "TextFrame": Obj(TextRange=Range(text)), "PlaceholderFormat": Obj(Type=kind), **kw})


def table(*rows):
    cells = [[Obj(Shape=shape(t)) for t in row] for row in rows]
    return Obj(Type=19, HasTable=-1, HasTextFrame=0, Table=Obj(Rows=Obj(Count=len(rows)), Columns=Obj(Count=len(rows[0])), Cell=lambda r, c: cells[r - 1][c - 1]))


class Shapes(Items):
    @property
    def Placeholders(self):
        return Items(s for s in self if s.Type == 14)


def layout(*kinds):
    return Obj(Shapes=Shapes(shape(kind=k) for k in kinds))


FRONT, CONTENT, TITLE_ONLY, BLANK = layout(3, 4), layout(1, 7), layout(1), layout()


class Deck:
    def __init__(self, *slides, layouts=(FRONT, CONTENT, TITLE_ONLY, BLANK), name="deck.pptx", path="D:\\w", showing=1, final=0):
        self.Name, self.Path, self.FullName, self.Saved, self.Final = name, path, f"{path}\\{name}" if path else name, -1, final
        self.master, self.undo = Obj(CustomLayouts=Items(layouts)), []
        self.SlideMaster, self.Application = self.master, Obj(StartNewUndoEntry=lambda: self.undo.append(1))
        self.Slides = Items()
        self.Slides.AddSlide = self.add
        for look, shapes, notes in slides:
            self.add(len(self.Slides) + 1, look, Shapes(shapes), notes)
        self.window = Obj(Presentation=self, View=Obj(Slide=Obj(SlideIndex=showing)) if showing else Obj())

    def add(self, at, look, shapes=None, notes=""):
        made = Obj(CustomLayout=Obj(Shapes=look.Shapes, Design=Obj(SlideMaster=self.master)), HasNotesPage=-1 if notes else 0,
                   Shapes=Shapes(shape(kind=s.PlaceholderFormat.Type) for s in look.Shapes) if shapes is None else shapes,
                   NotesPage=Obj(Shapes=Obj(Placeholders=Items([shape(kind=1, HasTextFrame=0), shape(notes, kind=2)]))))
        self.Slides.insert(at - 1, made)
        return made


def deck(**kw):
    return Deck((FRONT, [shape("Fair", 3), shape("", 4)], ""), (CONTENT, [shape("Costs", 1), shape("Rope 12\rBob, bob", 7)], "ask Bob"), **kw)


def letter(text="Bob\r"):
    return Obj(Document=Obj(Name="Document1", FullName="Document1", Path="", Saved=False, Content=Obj(Text=text)))


def pairs(windows):
    return [("powerpoint" if hasattr(w, "Presentation") else "word", i) for i, w in enumerate(windows)]


def read(*windows, document="", slide=0):
    return L.collect(pairs(windows), lambda i: windows[i], document, "", 100_000, lambda f: True, slide)


def change(*windows, begin=lambda: None, **args):
    return E.change(pairs(windows), lambda i: windows[i], E.OfficeEditArgs(**args), lambda f: True, begin)


# ---------------------------------------------------------------- read
def test_the_open_presentation_reads_like_a_saved_one():
    d = deck(showing=2)
    d.Slides[0].Shapes += [table(["a", "b"], ["", "d"]), Obj(Type=6, GroupItems=Items([shape("in a group"), Obj(Type=13, HasTable=0, HasTextFrame=0)]))]
    got = read(d.window, letter())
    assert got["text"] == "## Slide 1\nFair\na\tb\n\td\nin a group\n## Slide 2\nCosts\nRope 12\nBob, bob\n(notes) ask Bob"
    assert (got["app"], got["slides"], got["showing"], got["saved"], len(got["open"])) == ("powerpoint", 2, 2, True, 2)
    saved = O.read_pptx(zipfile.ZipFile(io.BytesIO(O.pptx_bytes([{"title": "Costs", "bullets": ["Rope 12"]}]))))
    assert saved == L.slide_text(Obj(Shapes=Shapes([shape("Costs", 1), shape("Rope 12", 2)]), HasNotesPage=0), 1)


def test_one_slide_the_one_showing_and_one_that_is_not_there():
    d = deck(showing=2)
    assert read(d.window, slide=1)["text"] == "## Slide 1\nFair" and read(d.window, slide=-1)["slide"] == 2
    for window, slide in ((d.window, 3), (deck(showing=0).window, -1)):
        with pytest.raises(L.ToolError) as e:
            read(window, slide=slide)
        assert e.value.status == 404
    with pytest.raises(L.ToolError, match="has no slides"):
        read(letter(), slide=1)


# ---------------------------------------------------------------- slides added
def test_a_slide_takes_the_look_of_the_one_before_it_and_never_the_front_pages():
    d = deck()
    got = change(d.window, slides=[{"title": "Next", "bullets": ["one", "two\nlines"]}])
    assert (got["first_slide"], got["slides"], got["added"]) == (3, 3, "## Slide 3\nNext\none\ntwo lines") and "path" not in got
    assert d.Slides[2].CustomLayout.Shapes is CONTENT.Shapes and d.undo == [1]
    got = change(d.window, slides=[{"title": "First", "bullets": ["x"]}, {"title": "Then"}], after=1)
    assert got["added"] == "## Slide 2\nFirst\nx\n## Slide 3\nThen" and d.Slides[1].CustomLayout.Shapes is CONTENT.Shapes
    assert d.Slides[2].CustomLayout.Shapes is TITLE_ONLY.Shapes            # no empty "Click to add text" left behind
    assert change(d.window, slides=[{"title": "Zero"}], after=0)["first_slide"] == 1


def test_nothing_is_added_where_it_cannot_be_written():
    begun = []
    for d, args, status in ((deck(), {"after": 9}, 404), (deck(final=-1), {}, 409), (Deck(layouts=(BLANK,)), {}, 409)):
        with pytest.raises(L.ToolError) as e:
            change(d.window, begin=lambda: begun.append(1), slides=[{"title": "x", "bullets": ["y"]}], **args)
        assert e.value.status == status and not d.undo
    assert not begun
    with pytest.raises(L.ToolError, match="open in PowerPoint"):
        change(letter(), slides=[{"title": "x"}])


@pytest.mark.parametrize("args", [{"slides": [{"title": " "}]}, {"slides": [{"title": "a"}], "text": "b"}, {"text": "a", "after": 1}, {"slides": [{"title": "a"}] * 41}])
def test_what_is_no_slide_is_refused(args):
    with pytest.raises(ValueError):
        E.OfficeEditArgs(**args)


def test_a_presentation_made_here_has_a_layout_a_new_slide_can_be_written_on():
    """The probe: PowerPoint gave every slide added to one no title and no body."""
    with zipfile.ZipFile(io.BytesIO(O.pptx_bytes([{"title": "One", "bullets": ["a"]}]))) as z:
        kinds = re.findall(r'<p:ph type="(\w+)"', z.read("ppt/slideLayouts/slideLayout1.xml").decode())
        assert kinds == ["title", "body"] == re.findall(r'<p:ph type="(\w+)"', z.read("ppt/slides/slide1.xml").decode())


# ---------------------------------------------------------------- a text replaced
def test_a_text_is_replaced_on_every_slide_and_in_the_notes():
    d = deck()
    d.Slides[0].Shapes.append(table(["bob"]))
    assert change(d.window, find="Bob", replace_with="Bobby")["replaced"] == 4
    assert read(d.window)["text"].count("Bobby") == 4 and d.undo == [1]
    with pytest.raises(L.ToolError, match="Nothing was changed"):
        change(d.window, find="zebra", replace_with="x")
    doc = letter()
    assert change(doc, d.window, document="powerpoint", find="Rope", replace_with="Tape")["app"] == "powerpoint"


# ---------------------------------------------------------------- the service
def slides(title, *bullets, **kw):
    return {"slides": [{"title": title, "bullets": list(bullets)}], **kw}


@pytest.mark.parametrize("goal,edit", [
    (f"Add a slide to {P}: Next steps: call Bob, order rope", slides("Next steps", "call Bob", "order rope")),
    (f"add a slide to {P} titled Budget with the bullets: Rope 1,200, Tape 5.", slides("Budget", "Rope 1,200", "Tape 5")),
    (f'Add a new slide to {P} called "Budget" with bullets "Rope, long" and "Tape"', slides("Budget", "Rope, long", "Tape")),
    (f"add a slide after slide 2 of {P}: Costs\n- Rope\n- Tape", slides("Costs", "Rope", "Tape", after=2)),
    (f"In {P}, add a slide after slide 2 titled Costs with bullet points: Rope; Tape", slides("Costs", "Rope", "Tape", after=2)),
    (f"add a slide titled Thanks to the end of {P}.", slides("Thanks")), (f"add a slide to {P}: Thank you!", slides("Thank you!")),
    (f"replace Bob with Rob in {P}", {"document": "powerpoint", "find": "Bob", "replace_with": "Rob"})])
def test_his_literal_slide_needs_no_model(goal, edit):
    flow = D.compile_office(goal, TOOLS)
    assert flow["workflow"] == D.WORKFLOW_EDIT and flow["steps"][0]["args"]["edit"] == edit
    E.OfficeEditArgs(**edit)


@pytest.mark.parametrize("goal", [
    f"add a slide about costs to {P}", f"add a slide to {P} with three bullets about rope", f"add a slide to {P}: a summary of the meeting",
    f"add a slide to {P} titled Budget and make it blue", f"add a slide to {P}: Budget: a, b and save it", f"add a slide to {P} with a chart",
    f"delete slide 2 of {P}", f'add "hi" to {P}', f"add a slide titled Budget with our latest numbers to {P}", f"add a slide to {P}",
    f"add 3 slides to {P}: a, b, c", f"add a slide titled News to {P} then email it to Bob", "add a slide to the spreadsheet I have open: a",
    f"present {P}", f"email {P} to Bob"])
def test_a_slide_to_be_written_for_him_is_the_planners(goal):
    assert D.compile_office(goal, TOOLS) is None


@pytest.mark.parametrize("goal,ask,slide", [
    (f"what does slide 3 of {P} say?", "text", 3), (f"what's on this slide of {P}", "text", -1), (f"how many slides does {P} have?", "count", None),
    (f"read {P}", "text", None), ("how many slides are in the slides that are open", "count", None), (f"what does {P} say about the budget?", "question", None)])
def test_what_is_read(goal, ask, slide):
    got = D.compile_office(goal, TOOLS)["steps"][0]["args"]
    assert (got["open"], got["ask"], got.get("slide")) == ("powerpoint", ask, slide)


def run(goal, reply, answer=None):
    calls, asked = [], []

    async def execute_tool(tool, args, timeout_seconds):
        calls.append((tool, args))
        return {"ok": True, "result": reply}

    async def chat_json(messages, schema):
        asked.append(messages[1]["content"])
        return {"message": {"content": json.dumps(answer)}}
    flow = D.compile_office(goal, TOOLS)
    return asyncio.run(D.run_step(flow["steps"][0], flow, run_id="1", ports=Obj(execute_tool=execute_tool, chat_json=chat_json))), calls, asked


def test_the_answers():
    d = deck(showing=2)
    out, calls, asked = run(f"what does slide 1 of {P} say", read(d.window, slide=1))
    assert calls == [("office_open", {"document": "powerpoint", "slide": 1})] and "Fair" in out["summary"] and "Costs" not in out["summary"] and not asked
    assert run(f"how many slides does {P} have", read(d.window))[0]["summary"] == "deck.pptx has 2 slides."
    _, _, asked = run(f"what does {P} say about rope?", read(d.window), {"answer": "12", "in_document": True})
    assert "the one showing now is slide 2" in asked[0]
    out, calls, _ = run(f"add a slide to {P}: End: a, b", change(d.window, **slides("End", "a", "b")))
    assert out["ok"] and out["summary"].startswith("Added slide 3 to deck.pptx, which now has 3:\n\nEnd\na\nb") and len(calls) == 1
    assert "not saved yet" in out["summary"] and "Ctrl+Z takes it back" in out["summary"]


def test_the_slides_text_is_not_kept_in_the_ledger(tmp_path):
    db = tmp_path / "l.db"
    assert ledger.record_tool(db, "office_edit", slides("secret plan", "secret point"), {"ok": True, "result": {"ok": True}})
    kept = b"".join(p.read_bytes() for p in tmp_path.iterdir())
    assert b"office_edit" in kept and b"secret" not in kept


# ---------------------------------------------------------------- the bench
def test_the_bench_task_reads_the_open_presentation(monkeypatch, tmp_path):
    task = next(t for t in json.loads((ROOT / "scripts/bench/tasks.json").read_text(encoding="utf-8"))["tasks"] if t["id"] == "desktop.open_deck_add_slide")
    assert task["only_if_closed"] == ["powerpnt"] and task_gen.harmless_problems(task) == []
    d = Deck((CONTENT, [shape("Fair 2027", 1), shape("Hall B\rTwo days", 7)], ""), name="benchdeck.pptx")
    change(d.window, **D.edit_request(task["goal"])["edit"])
    sent = []
    monkeypatch.setattr(RB, "host_tool", lambda tool, args, timeout=30: sent.append((tool, args)) or {"result": read(d.window)})
    assert RB.run_check(task["checks"][0], tmp_path, {})[0]
    RB.run_pre({**task["pre"][0], "path": "{bench_dir}/benchdeck.pptx"}, tmp_path)
    assert sent[-1][0] == "office_write" and sent[-1][1]["slides"] == task["pre"][0]["slides"]
    with pytest.raises(SystemExit):
        RB.run_pre({**task["pre"][0], "path": str(tmp_path.parent / "x.pptx")}, tmp_path)

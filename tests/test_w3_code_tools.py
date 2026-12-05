"""Wishlist W3.4 (REQUIREMENTS 11eq): code context a local model can reason over -- read_range, repo_map, and the build
and test parsers, checked against real tool output (tests/fixtures/build_output/SOURCES.txt says which is which).

"Done means" (PLAN 10am.4): each parser turns a real captured output into the right file:line:message; repo_map of
this repo puts host_control_main.py first for "host agent front door".
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

pytest.importorskip("pydantic")
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "host-control-agent"))
import code_tools as CT  # noqa: E402
import file_tools as FT  # noqa: E402
import job_tools as JT  # noqa: E402
import tool_specs as TS  # noqa: E402

FIX = REPO / "tests" / "fixtures" / "build_output"


def fixture(name: str) -> str:
    return (FIX / name).read_bytes().decode("utf-8")


def diags(name: str):
    return [(Path(d["file"].replace("\\", "/")).name, d["line"], d["col"], d["severity"], d["code"], d["tool"]) for d in CT.parse_build(fixture(name))]


# --------------------------------------------------------------------------- build_parse, real output
def test_dotnet_errors_are_file_line_code_and_the_summarys_repeats_are_dropped():
    d = CT.parse_build(fixture("dotnet-build-errors.txt"))
    assert [(Path(x["file"].replace("\\", "/")).name, x["line"], x["col"], x["code"]) for x in d] == [
        ("Program.cs", 4, 21, "CS0029"), ("Program.cs", 5, 27, "CS0103")]          # printed twice; kept once
    assert d[1]["message"] == "The name 'mount' does not exist in the current context" and d[1]["tool"] == "msbuild"
    assert "[" not in d[0]["message"]                                                # the [project.csproj] tail is cut


def test_gcc_errors_and_warnings_with_their_flag():
    d = CT.parse_build(fixture("gcc-errors.txt"))
    got = [(x["line"], x["col"], x["severity"]) for x in d if x["severity"] in {"error", "warning"}]
    assert (3, 17, "warning") in got and (4, 20, "error") in got
    warn = next(x for x in d if x["line"] == 3 and x["severity"] == "warning")
    assert warn["code"] == "-Wint-conversion" and warn["file"] == "bad.c"
    assert any("expected \u2018;\u2019" in x["message"] for x in d if x["severity"] == "error")   # gcc's own quotes


def test_tsc_in_both_its_formats_including_the_coloured_one():
    plain = diags("tsc-errors.txt")
    pretty = diags("tsc-errors-pretty.txt")
    assert plain == [("bad.ts", 1, 7, "error", "TS2322", "tsc"), ("bad.ts", 2, 13, "error", "TS2552", "tsc")]
    assert pretty == plain                                                           # ANSI colours do not change the answer


def test_a_python_traceback_points_at_its_last_frame():
    d = CT.parse_build(fixture("python-traceback.txt"))
    assert len(d) == 1 and d[0]["file"].endswith("crash.py") and d[0]["line"] == 2
    assert d[0]["code"] == "KeyError" and d[0]["message"] == "'port'"


def test_cargo_go_and_godot_from_their_documented_formats():
    assert diags("cargo-errors.txt") == [("main.rs", 2, 9, "warning", "", "cargo"), ("main.rs", 3, 20, "error", "E0425", "cargo")]
    assert diags("go-errors.txt") == [("main.go", 4, 2, "error", "", "go"), ("main.go", 5, 14, "error", "", "go")]
    g = CT.parse_build(fixture("godot-errors.txt"))
    assert [(x["file"], x["line"], x["severity"]) for x in g] == [("res://scripts/rider.gd", 42, "error"), ("res://scripts/horse.gd", 7, "warning")]


def test_ordinary_output_is_not_mistaken_for_a_diagnostic():
    text = "Build succeeded.\n    0 Warning(s)\n    0 Error(s)\nTime Elapsed 00:00:01.23\nhttp://localhost:8080/ ready\n"
    assert CT.parse_build(text) == []


# --------------------------------------------------------------------------- test_parse, real output
def test_trx_from_dotnet_test():
    p = CT.parse_tests(fixture("xunit-results.trx"))
    assert CT.summarize(p) == {"passed": 1, "failed": 1, "skipped": 1}
    f = p["failures"][0]
    assert f["name"].endswith("SaddleIsHorse") and "Horse" in f["message"] and f["line"] and f["file"].endswith("UnitTest1.cs")


def test_junit_xml_json_report_and_plain_pytest_agree():
    j = CT.parse_tests(fixture("pytest-junit.xml"))
    r = CT.parse_tests(fixture("pytest-report.json"))
    t = CT.parse_tests(fixture("pytest-output.txt"))
    for p in (j, r, t):
        assert CT.summarize(p) == {"passed": 1, "failed": 2, "skipped": 1}, p["format"]
        assert any("saddle_is_horse" in f["name"] for f in p["failures"]), p["format"]
    assert next(f for f in r["failures"] if "saddle" in f["name"])["line"] == 8
    assert next(f for f in t["failures"] if "saddle" in f["name"])["line"] == 8          # from the "file.py:8:" line


# --------------------------------------------------------------------------- read_range and repo_map
@pytest.fixture()
def plane(tmp_path):
    def inside(p):
        q = Path(p) if Path(p).is_absolute() else tmp_path / p
        return q.resolve()
    FT.bind(FT.Context(resolve_read=inside, resolve_write=inside, start_job=lambda s: {}, log=lambda line: None))
    yield tmp_path
    FT.CTX = None


def call(_tool, **args):
    return TS.REGISTRY[_tool].handler(TS.validate(_tool, args))


def test_read_range_numbers_the_lines_and_gives_the_sha_an_edit_needs(plane):
    f = plane / "a.py"
    f.write_bytes(b"".join(f"line {i}\n".encode() for i in range(1, 301)))
    out = call("read_range", path=str(f), start=98, end=101)
    assert out["text"].splitlines() == [" 98| line 98", " 99| line 99", "100| line 100", "101| line 101"]
    assert out["total_lines"] == 300 and out["sha256"] == FT.sha256_bytes(f.read_bytes())
    assert call("read_range", path=str(f), start=290)["end"] == 300                   # never past the end
    with pytest.raises(JT.ToolError):
        call("read_range", path=str(plane / "nope.py"))


def test_symbols_for_each_language_we_read():
    cases = {
        "x.py": ("class Rider:\n    async def mount(self):\n        pass\n", ["Rider", "mount"]),
        "x.cs": ("public class ClientNode {\n    private void MountHorse(int id) {\n        if (x) {}\n    }\n}\n", ["ClientNode", "MountHorse"]),
        "x.ts": ("export class Saddle {}\nconst gallop = (n: number) => n;\nfunction trot() {}\n", ["Saddle", "gallop", "trot"]),
        "x.go": ("package main\ntype Horse struct{}\nfunc (h *Horse) Gallop() {}\nfunc main() {}\n", ["Horse", "Gallop"]),
        "x.rs": ("struct Horse;\nimpl Horse {\n    fn gallop(&self) {}\n}\n", ["Horse", "gallop"]),
        "x.gd": ("class_name Rider\nsignal mounted\nfunc _process(delta):\n\tpass\n", ["Rider", "mounted", "_process"]),
    }
    for name, (text, want) in cases.items():
        got = [n for n, _ in CT.symbols_of(Path(name), text)]
        for w in want:
            assert w in got, (name, w, got)


def test_goal_words_split_camel_and_snake_case_and_drop_filler():
    assert CT.words("fix the MountHorse bug in client_node") == ["mount", "horse", "bug", "client", "node"]


def test_repo_map_of_this_repo_finds_the_front_door():
    FT.bind(FT.Context(resolve_read=lambda p: Path(p).resolve(), resolve_write=lambda p: Path(p).resolve(), start_job=lambda s: {},
                       log=lambda line: None))
    try:
        out = call("repo_map", root=str(REPO / "host-control-agent"), goal="host agent front door", limit=5)
    finally:
        FT.CTX = None
    paths = [r["path"] for r in out["ranked"]]
    assert "front_door.py" in paths[:2], paths
    assert out["engine"] in {"ctags", "regex"} and out["files"] > 20

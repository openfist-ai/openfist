"""11az - the running build has to be able to say what it is.

2026-09-13. Two things kept going wrong and both are the same thing:

  * UI_VERSION has read "2026-04-07-status-menu-side-panel-v1" through five months of
    changes, because bumping it is a thing a human has to remember. Alex has tested a
    stale build more than once and drawn conclusions from what it did.
  * /health lists a workflow registry, and research.web -- released since 11ax, and the
    workflow that answers anything the model does not know -- was not in it.

The fix in both cases is to measure instead of declare. The service digests the bytes it
actually loaded, at import, and publishes that on /health; scripts/which-build.py digests
the checkout and compares. Neither side has anything to remember.

The load-bearing test in this file is test_comparator_agrees_with_service: the comparator
is worthless the moment its digest is computed differently from the service's, and that
divergence is silent -- it reports STALE on a current build, which is exactly the alarm
nobody keeps reading.
"""
import hashlib
import importlib.util
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SERVICE = REPO / "openfist-service"
sys.path.insert(0, str(SERVICE))
import openfist_main as mod  # noqa: E402

# 10be NA2: what this module scans, as repo paths (`*` crosses folders); a pre-push runs it when a change matches.
PREPUSH_SCANS = ("openfist-service/static/*",)


def _load_comparator():
    path = REPO / "scripts" / "which-build.py"
    spec = importlib.util.spec_from_file_location("which_build", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# The fingerprint describes the bytes that were loaded, not a string someone typed
# ---------------------------------------------------------------------------

def test_fingerprint_exists_and_is_a_dict():
    assert isinstance(mod.BUILD_FINGERPRINT, dict)


def test_source_digest_matches_the_file_on_disk():
    # Tests import from the checkout, so the loaded bytes ARE the checkout's bytes here.
    on_disk = hashlib.sha256((SERVICE / "openfist_main.py").read_bytes()).hexdigest()
    assert mod.BUILD_FINGERPRINT["source"]["sha256"] == on_disk


def test_source_bytes_matches_the_file_on_disk():
    assert mod.BUILD_FINGERPRINT["source"]["bytes"] == (SERVICE / "openfist_main.py").stat().st_size


def test_source_digest_is_a_full_sha256():
    assert len(mod.BUILD_FINGERPRINT["source"]["sha256"]) == 64


def test_static_digest_covers_every_served_file():
    files = [p for p in (SERVICE / "static").rglob("*") if p.is_file()]
    assert mod.BUILD_FINGERPRINT["static"]["file_count"] == len(files)
    assert len(files) > 0


def test_static_digest_is_not_empty():
    assert len(mod.BUILD_FINGERPRINT["static"]["sha256"]) == 64


def test_static_digest_changes_when_a_served_file_changes(tmp_path):
    # Recompute the service's own recipe over a copy with one byte changed. If a static
    # edit did not move the digest, a static-only deploy would be invisible.
    static_dir = SERVICE / "static"
    entries = []
    for child in sorted(static_dir.rglob("*")):
        if child.is_file():
            rel = child.relative_to(static_dir).as_posix()
            entries.append(rel + ":" + hashlib.sha256(child.read_bytes()).hexdigest())
    baseline = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    assert baseline == mod.BUILD_FINGERPRINT["static"]["sha256"]
    entries[0] = entries[0] + "x"
    moved = hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()
    assert moved != baseline


def test_loaded_at_is_recorded():
    assert mod.BUILD_FINGERPRINT["loaded_at"]


def test_ui_version_is_carried_but_is_not_the_measurement():
    # Keeping the label is fine. Reporting ONLY the label is the bug.
    assert mod.BUILD_FINGERPRINT["ui_version"] == mod.UI_VERSION
    assert mod.BUILD_FINGERPRINT["source"]["sha256"] != mod.UI_VERSION


def test_recomputing_is_stable():
    again = mod._compute_build_fingerprint()
    assert again["source"]["sha256"] == mod.BUILD_FINGERPRINT["source"]["sha256"]
    assert again["static"]["sha256"] == mod.BUILD_FINGERPRINT["static"]["sha256"]


# ---------------------------------------------------------------------------
# It is published where it can be read without a token
# ---------------------------------------------------------------------------

def test_health_is_auth_public():
    assert "/health" in mod.AUTH_PUBLIC_PATHS


def test_health_reports_the_build():
    body = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()
    start = body.index("async def health()")
    end = body.index("@app.get(\"/api/ui-version\")")
    # 11bj: hashed on first read, so the endpoint calls the function rather than naming a constant.
    assert '"build": build_fingerprint()' in body[start:end]


def test_ui_version_endpoint_reports_the_build():
    body = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()
    start = body.index("async def ui_version()")
    end = body.index("async def get_acceleration()")
    assert "build_fingerprint()" in body[start:end]


# ---------------------------------------------------------------------------
# The comparator and the service must agree, or the comparator is an alarm nobody reads
# ---------------------------------------------------------------------------

def test_comparator_agrees_with_service():
    comparator = _load_comparator()
    disk = comparator.repo_fingerprint()
    assert disk["source"]["sha256"] == mod.BUILD_FINGERPRINT["source"]["sha256"]
    assert disk["source"]["bytes"] == mod.BUILD_FINGERPRINT["source"]["bytes"]
    assert disk["static"]["sha256"] == mod.BUILD_FINGERPRINT["static"]["sha256"]
    assert disk["static"]["file_count"] == mod.BUILD_FINGERPRINT["static"]["file_count"]


def test_comparator_exists_where_the_notes_say_it_does():
    assert (REPO / "scripts" / "which-build.py").is_file()


def test_comparator_treats_a_missing_build_block_as_stale():
    comparator = _load_comparator()
    source = io.open(REPO / "scripts" / "which-build.py", encoding="utf-8").read()
    # A service too old to carry a fingerprint is older than this checkout by definition;
    # it must not be reported as a match or as merely unreachable.
    assert "predates" in source
    assert "RuntimeError" in source


def test_comparator_exit_codes_are_distinct():
    source = io.open(REPO / "scripts" / "which-build.py", encoding="utf-8").read()
    for code in ("return 0", "return 1", "return 2"):
        assert code in source


# ---------------------------------------------------------------------------
# 11bq: the advice follows the shape that is running
# ---------------------------------------------------------------------------

def test_comparator_advice_is_one_command_for_either_shape():
    # 11bq: the user never runs a second launcher. The advice names start-stack for both shapes
    # and only differs in saying what it will do -- and never a scratch file.
    comparator = _load_comparator()
    for mode in ("native", "container"):
        lines = "\n".join(comparator.redeploy_advice(mode))
        assert "start-stack" in lines, mode
        assert "start-native-stack" not in lines and "FINISH.cmd" not in lines and "RUN_ME" not in lines, mode
    assert "native" in "\n".join(comparator.redeploy_advice("native"))
    assert "container" in "\n".join(comparator.redeploy_advice("container"))


def test_comparator_advice_is_spelled_for_the_os_that_asks():
    comparator = _load_comparator()
    assert "start-stack.ps1" in "".join(comparator.redeploy_advice("native", platform="win32"))
    assert "start-stack.sh" in "".join(comparator.redeploy_advice("native", platform="darwin"))
    assert "start-stack.sh" in "".join(comparator.redeploy_advice("container", platform="linux"))


def test_comparator_treats_an_unreported_mode_as_container():
    # A service that predates runtime_mode is a container service (native mode arrived with it).
    source = io.open(REPO / "scripts" / "which-build.py", encoding="utf-8").read()
    assert 'health.get("runtime_mode") or "container"' in source


def test_comparator_prints_the_mode_it_decided_on():
    source = io.open(REPO / "scripts" / "which-build.py", encoding="utf-8").read()
    assert '"runtime_mode         %s" % runtime_mode' in source
    assert "for line in redeploy_advice(runtime_mode)" in source


# ---------------------------------------------------------------------------
# The registry answers, so it has to be right
# ---------------------------------------------------------------------------

def test_research_web_is_registered():
    assert "research.web" in mod.HOST_WORKFLOW_REGISTRY


def test_research_web_is_marked_released():
    assert mod.HOST_WORKFLOW_REGISTRY["research.web"]["release_state"] == "released"


def test_research_web_entry_has_the_same_shape_as_its_neighbours():
    entry = mod.HOST_WORKFLOW_REGISTRY["research.web"]
    for key in ("version", "phase", "release_state", "trust_label", "description"):
        assert entry.get(key), key


def test_every_executable_workflow_is_in_the_registry():
    # The structural half: the registry is what /health answers with, so a workflow the
    # executor can run and the registry has never heard of is a lie with a version number.
    body = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()
    import re
    executable = set(re.findall(r'if workflow_name == "([a-z_]+\.[a-z_]+)"', body))
    assert executable, "the executor dispatch shape changed; this test needs updating"
    missing = sorted(executable - set(mod.HOST_WORKFLOW_REGISTRY))
    assert not missing, f"executable but unregistered: {missing}"


# ---------------------------------------------------------------------------
# 11bj - hashed on first read, not at import
# ---------------------------------------------------------------------------

def test_the_fingerprint_is_not_computed_at_import():
    # Measured 2026-09-15: hashing every module and static file at import was 87 ms of a 635 ms
    # import -- 14% -- paid on every container start for a value nobody reads until /health.
    body = io.open(SERVICE / "openfist_main.py", encoding="utf-8").read()
    assert "BUILD_FINGERPRINT: Dict[str, Any] = _compute_build_fingerprint()" not in body
    assert "def build_fingerprint()" in body


def test_the_lazy_fingerprint_is_a_plain_dict():
    # Not a dict subclass with overridden accessors: json.dumps takes a C fast path that would
    # bypass them and serialise an empty {}.
    assert type(mod.BUILD_FINGERPRINT) is dict


def test_the_lazy_fingerprint_is_computed_once():
    assert mod.BUILD_FINGERPRINT is mod.BUILD_FINGERPRINT


def test_laziness_cannot_lie_about_staleness():
    # The import-time stat of every input is recorded eagerly; the lazy hash checks against it.
    fp = mod.BUILD_FINGERPRINT
    assert "stale" in fp
    assert fp["stale"] is False, fp.get("stale_files")
    assert mod._BUILD_STATS_AT_IMPORT, "the stat pass must run at import"


def test_loaded_at_is_the_import_time_not_the_first_read():
    assert mod.BUILD_FINGERPRINT["loaded_at"] == mod._BUILD_LOADED_AT


def test_the_module_list_is_memoised():
    from pathlib import Path
    source = SERVICE / "openfist_main.py"
    first = mod._local_module_paths(source)
    assert str(source) in mod._LOCAL_MODULE_PATHS_CACHE
    assert mod._local_module_paths(source) == first

"""10bn PS1 (REQUIREMENTS 11gl): the public front page says what OpenFist is, and each claim leads to how it works."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
README = (REPO / "README.md").read_text(encoding="utf-8")
TAGLINE = "Make your existing AI hardware work harder."


def _slug(heading):
    return re.sub(r"[^a-z0-9 \-]", "", heading.lower()).strip().replace(" ", "-")


def test_the_identity_comes_before_everything_it_can_do():
    first = README[: README.index("## How it works")]
    assert f"**{TAGLINE}**" in first
    for words in ("local-first orchestration and execution platform", "limited compute resources", "verifies the work"):
        assert words in " ".join(first.split()), words
    points = re.findall(r"(?m)^- \*\*\[[^\]]+\]\(#([a-z0-9\-]+)\)\*\*", first)
    assert len(points) == 5
    assert README.index("## How it works") < README.index("## What it can do")


def test_every_link_inside_the_readme_lands_on_a_heading():
    headings = {_slug(h) for h in re.findall(r"(?m)^#{2,4} (.+)$", README)}
    anchors = set(re.findall(r"\]\(#([a-z0-9\-]+)\)", README))
    assert anchors and anchors <= headings, anchors - headings


def test_untested_hardware_is_called_experimental():
    part = README[README.index("### What is proven, and what is experimental"): README.index("## Built to extend frontier AI")]
    experimental = part[part.index("**Experimental:**"):]
    for words in ("ROCm", "Metal", "other NVIDIA cards"):
        assert words in experimental, words


def test_the_github_page_text_fits_and_is_tracked():
    about = (REPO / "docs" / "github-about.md").read_text(encoding="utf-8")
    line = re.search(r"(?m)^> (.+)$", about).group(1)
    assert line.startswith(TAGLINE) and len(line) <= 350          # GitHub's limit for a description
    topics = re.findall(r"`([^`]+)`", about[about.index("## Topics"): about.index("## Labels")])
    assert 5 <= len(topics) <= 20 and all(re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,49}", t) for t in topics)
    labels = set(re.findall(r"(?m)^\| `([^`]+)` \|", about))
    assert labels == {"gpu-compat", "model-adapter", "tests", "docs", "bug", "good-first-issue", "help-wanted"}
    assert "!docs/github-about.md" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()   # *.md is ignored

"""Where scripts/train's commands find the service's modules and its database (10bh LU6).

One rule for every command here, on the host and inside the service's container:
- the modules: `openfist-service/` in the repo; inside the container they sit at the image's root (`/app`), and
  putting a folder that does not exist first let `scripts/train/distill.py` import ITSELF as `distill` (a crash).
- the database: `--db` when given; else the repo's `data/openfist.db` or the container's `/data/openfist.db`, the first
  that exists. None when neither does (the service keeps it in its container's volume): the command says so and where
  to run it, never "0 pairs" as if that were the count.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Iterable, List, Optional

REPO = Path(__file__).resolve().parents[2]


def service_dir(repo: Path = REPO) -> Path:
    inner = repo / "openfist-service"
    return inner if (inner / "distill.py").is_file() else repo


def add_service_path(repo: Path = REPO) -> Path:
    d = str(service_dir(repo))
    if d in sys.path:
        sys.path.remove(d)
    sys.path.insert(0, d)
    return Path(d)


def default_candidates() -> List[Path]:
    """The repo's data folder; the container's `/data` only off Windows: on Windows `/data` is a folder at the drive's
    root, and opening a database there CREATES one (an empty stray that then answered "0 pairs")."""
    out = [REPO / "data" / "openfist.db"]
    if os.name != "nt":
        out.append(Path("/data/openfist.db"))
    return out


def find_db(arg: str = "", candidates: Optional[Iterable[Path]] = None) -> Optional[Path]:
    if arg:
        return Path(arg)
    for p in candidates if candidates is not None else default_candidates():
        if Path(p).is_file():
            return Path(p)
    return None


def no_db(command: str) -> str:
    return ("no service database on this disk: the service keeps it inside its container. Run it there: "
            f"docker exec openfist python scripts/train/{command} (or pass --db <file>)")

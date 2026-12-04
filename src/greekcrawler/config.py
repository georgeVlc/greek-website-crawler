"""Read the shared project configuration, independently of the shell directory."""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re
import json
import yaml

# the project root is two levels above src/greekcrawler.
PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_FILE = PROJECT_ROOT / "config" / "project.yaml"


def load_config() -> dict:
    """Load the team's one YAML file and check the two assignment constraints."""
    with CONFIG_FILE.open(encoding="utf-8") as file:
        data = yaml.safe_load(file)
    if float(data["crawl"]["seconds_per_domain"]) < 1:
        raise ValueError("The assignment limits requests to one per second per domain")
    if float(data["qualification"]["min_greek_word_share"]) != 0.5:
        raise ValueError("The official Greek-word threshold is 0.5")
    fraction = float(data["frontier"].get("startup_pending_fraction", 0.70))
    if not 0 < fraction <= 1:
        raise ValueError("frontier.startup_pending_fraction must be between 0 and 1")
    return data


def config_hash(data: dict) -> str:
    """Return a stable identifier so saved records identify their exact settings."""
    body = json.dumps(data, sort_keys=True, ensure_ascii=False)
    return sha256(body.encode("utf-8")).hexdigest()[:16]


def workspace_for_db(db_path: str | Path, default_db: str | Path) -> Path:
    """Keep generated logs/reports/JOBDIRs separate for distinct worker databases.

    The normal coordinator keeps the historical output/ layout. Other DBs get
    deterministic isolated output/workers/<db-name>-<short-hash>/ directories.
    Only SQLite's database file itself stays at the caller-provided --db path.
    """
    current = Path(db_path).resolve()
    default = Path(default_db).resolve()
    if current == default:
        return PROJECT_ROOT / "output"
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", current.stem)[:40] or "worker"
    digest = sha256(str(current).encode("utf-8")).hexdigest()[:8]
    return PROJECT_ROOT / "output" / "workers" / f"{safe}-{digest}"

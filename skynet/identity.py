"""Server-side token mapping. Scope and role never come from the caller."""

import json
from dataclasses import dataclass
from pathlib import Path

from skynet.models import Scope
from skynet.store import DATA_DIR


@dataclass(frozen=True)
class Identity:
    actor_id: str
    scope: Scope
    role: str


def load_identities(data_dir: Path = DATA_DIR) -> dict[str, Identity]:
    entries = json.loads((data_dir / "identities.json").read_text("utf-8"))
    return {
        e["token"]: Identity(
            actor_id=e["actor_id"],
            scope=Scope(school_id=e["school_id"], base_id=e["base_id"]),
            role=e["role"],
        )
        for e in entries
    }

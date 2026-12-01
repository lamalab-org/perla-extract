"""Say where an extraction comes from: which annotation folder or which model run.

Only the transparent view and the administrator's export use this. A comparison stores
the source of both sides when it is created; for comparisons created before that, a run
is recognized by the hash of its ``extraction.json`` in the local run folders.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

STAGES = ["read", "assemble", "refine", "repair", "enrich"]


class Source(BaseModel):
    """The origin of one side of a comparison."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["ground_truth", "run", "seed"]
    name: str = Field(max_length=300)
    # Whether the comparison stored this, or it was found afterwards by its hash.
    found: Literal["recorded", "matched", "unknown"] = "recorded"
    revision: int | None = None
    models: dict[str, str] = Field(default_factory=dict)
    cost_usd: float | None = None
    calls: int | None = None
    elapsed_seconds: float | None = None
    status: str | None = Field(default=None, max_length=100)
    started_at: str | None = Field(default=None, max_length=60)
    run_id: str | None = Field(default=None, max_length=100)
    values_removed: int | None = None


def payload_digest(value: object) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


def _json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _started(folder: Path) -> str | None:
    try:
        with (folder / "events.jsonl").open(encoding="utf-8") as events:
            value = json.loads(events.readline())
    except (OSError, ValueError):
        return None
    stamp = value.get("timestamp") if isinstance(value, dict) else None
    return stamp if isinstance(stamp, str) else None


def describe_run(folder: Path) -> Source:
    """Read a run folder; whatever it does not contain stays unknown."""

    report = _json(folder / "report.json")
    configuration = _json(folder / "run_configuration.json")
    usage = report.get("usage") or {}
    policies = configuration.get("resolved_stage_policies") or {}
    used = {
        "read": configuration.get("use_claim_ledger", True),
        "refine": configuration.get("use_refinement", True),
        "repair": configuration.get("use_targeted_repair", True),
        "enrich": configuration.get("use_enrichment", True),
    }
    return Source(
        kind="run",
        name=folder.resolve().name,
        models={
            stage: str(policies[stage]["model"])
            for stage in STAGES
            if stage in policies
            and policies[stage].get("model")
            and used.get(stage, True)
        },
        cost_usd=usage.get("total_cost_usd"),
        calls=usage.get("live_calls"),
        elapsed_seconds=report.get("elapsed_seconds"),
        status=report.get("status"),
        started_at=_started(folder),
        run_id=report.get("run_id"),
        values_removed=report.get("conservative_removal_count"),
    )


class RunFolders:
    """Find a run by the hash of its extraction, below some local folders."""

    def __init__(self, folders: Iterable[Path] = ()) -> None:
        self.folders = [Path(folder) for folder in folders]
        self._digests: dict[tuple[Path, int], str] = {}

    def find(self, native_sha256: str) -> Source | None:
        for folder in self.folders:
            for path in sorted(folder.glob("**/extraction.json")):
                try:
                    key = (path, path.stat().st_mtime_ns)
                except OSError:
                    continue
                if key not in self._digests:
                    self._digests[key] = payload_digest(_json(path))
                if self._digests[key] == native_sha256:
                    return describe_run(path.parent).model_copy(
                        update={"found": "matched"}
                    )
        return None

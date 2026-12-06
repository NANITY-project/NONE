"""Assumptions with provenance and status (Python port of the idea in Project-Infinite pins).

Rules:
  unverified   default. Absence of evidence never upgrades it.
  verified     a covering check ran and PASSED after the assumption was written.
  contradicted a covering check failed.
A watched file or param changing sends the assumption back to unverified.
Only the controller (not the model) can mark an assumption verified.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .checks import CheckResult
from .params import ParamStore

UNVERIFIED, VERIFIED, CONTRADICTED = "unverified", "verified", "contradicted"


def _fingerprint(workdir: Path, params: ParamStore, watch_files: list[str], watch_params: list[str]) -> str:
    h = hashlib.sha256()
    for f in sorted(watch_files):
        p = workdir / f
        h.update(f.encode())
        h.update(p.read_bytes() if p.exists() else b"<missing>")
    for n in sorted(watch_params):
        h.update(n.encode())
        h.update(json.dumps(params.get(n) if params.has(n) else None, sort_keys=True).encode())
    return h.hexdigest()


@dataclass
class Assumption:
    key: str
    text: str
    owner: str = "model"                 # model | tester | user
    check: str = ""                      # name of the covering check in the Registry
    watch_files: list[str] = field(default_factory=list)
    watch_params: list[str] = field(default_factory=list)
    status: str = UNVERIFIED
    fingerprint: str = ""


class AssumptionStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.items: dict[str, Assumption] = {}
        if self.path.exists():
            for k, v in json.loads(self.path.read_text()).items():
                self.items[k] = Assumption(**v)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({k: asdict(v) for k, v in self.items.items()}, indent=2))

    def add(self, a: Assumption, workdir: Path, params: ParamStore) -> None:
        a.status = UNVERIFIED
        a.fingerprint = _fingerprint(workdir, params, a.watch_files, a.watch_params)
        self.items[a.key] = a
        self.save()

    def refresh(self, results: list[CheckResult], workdir: Path, params: ParamStore) -> list[str]:
        """Apply check results and staleness. Returns keys whose status changed."""
        by_name = {r.name: r for r in results}
        changed: list[str] = []
        for a in self.items.values():
            old = a.status
            fp = _fingerprint(workdir, params, a.watch_files, a.watch_params)
            if fp != a.fingerprint:           # watched input moved: evidence is stale
                a.fingerprint = fp
                a.status = UNVERIFIED
            r = by_name.get(a.check)
            if r is not None and r.verified:
                a.status = VERIFIED if r.passed else CONTRADICTED
            if a.status != old:
                changed.append(a.key)
        if changed:
            self.save()
        return changed

    def by_status(self, status: str) -> list[Assumption]:
        return [a for a in self.items.values() if a.status == status]

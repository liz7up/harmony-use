"""Probe result models, build fingerprinting, serialization, and diffing.

Probes answer one question: "does capability X work on *this* device build?"
Because OpenHarmony evolves quickly and documented behavior diverges from real
hardware (see docs/device-quirks.md), every verdict is anchored to a build
fingerprint. Comparing two reports across a system update is how capability
unlocks and regressions are detected.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

# Verdicts a probe can produce.
YES = "yes"  # capability verified working
NO = "no"  # verified broken/absent on this build
UNKNOWN = "unknown"  # probe ran but could not decide
SKIP = "skip"  # preconditions missing (e.g. helper app not installed)

STATUSES = (YES, NO, UNKNOWN, SKIP)


@dataclass
class ProbeResult:
    probe_id: str
    title: str
    level: str  # "L0" | "L1" | "L2"
    status: str
    evidence: str = ""

    def to_dict(self):
        return {
            "probe_id": self.probe_id,
            "title": self.title,
            "level": self.level,
            "status": self.status,
            "evidence": self.evidence,
        }

    @staticmethod
    def from_dict(data):
        return ProbeResult(
            probe_id=data["probe_id"],
            title=data.get("title", data["probe_id"]),
            level=data.get("level", "L0"),
            status=data["status"],
            evidence=data.get("evidence", ""),
        )


@dataclass
class ProbeReport:
    fingerprint: dict
    results: list = field(default_factory=list)
    timestamp: float = 0.0
    harmony_use_version: str = ""

    def to_dict(self):
        return {
            "schema": "harmony-use-probe/1",
            "timestamp": self.timestamp,
            "harmony_use_version": self.harmony_use_version,
            "fingerprint": self.fingerprint,
            "results": [r.to_dict() for r in self.results],
        }

    @staticmethod
    def from_dict(data):
        return ProbeReport(
            fingerprint=data.get("fingerprint", {}),
            results=[ProbeResult.from_dict(r) for r in data.get("results", [])],
            timestamp=data.get("timestamp", 0.0),
            harmony_use_version=data.get("harmony_use_version", ""),
        )

    def save(self, path):
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, indent=2)

    @staticmethod
    def load(path):
        with open(path, encoding="utf-8") as fh:
            return ProbeReport.from_dict(json.load(fh))

    def result_map(self):
        return {r.probe_id: r for r in self.results}


def fingerprint_of(device):
    """Capture the build fingerprint a probe verdict is anchored to."""
    fp = {"captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    transport = getattr(device, "transport", None)
    if transport is not None:
        fp["transport"] = getattr(transport, "transport_kind", "unknown")
        fallback_reason = getattr(transport, "fallback_reason", None)
        if fallback_reason:
            fp["fallback_reason"] = fallback_reason
    try:
        info = device.info()
        fp.update(
            {
                "target": info.target,
                "model": info.model,
                "device_type": info.device_type.value if info.device_type else None,
                "api_version": info.api_version,
                "os_name": info.os_name,
            }
        )
    except Exception as exc:  # fingerprinting must never kill a probe run
        fp["error"] = f"device info unavailable: {exc}"
    try:
        displays = device.displays()
        fp["displays"] = [
            {
                "display_id": d.display_id,
                "width": d.width,
                "height": d.height,
                "density": d.density,
                "rotation": d.rotation,
            }
            for d in displays
        ]
    except Exception:
        pass
    return fp


@dataclass
class DiffEntry:
    probe_id: str
    title: str
    before: str
    after: str

    def to_dict(self):
        return {
            "probe_id": self.probe_id,
            "title": self.title,
            "before": self.before,
            "after": self.after,
        }


def diff_reports(old, new):
    """Compare two probe reports.

    Returns a dict with three lists: unlocked (was no/unknown/skip, now yes),
    regressed (was yes, now no/unknown), changed_other (any other status move),
    plus unchanged count. Missing probes on either side are reported as
    added/removed so build-to-build coverage changes stay visible.
    """
    old_map = old.result_map()
    new_map = new.result_map()
    unlocked, regressed, changed_other, added, removed = [], [], [], [], []
    unchanged = 0
    for probe_id, new_result in new_map.items():
        old_result = old_map.get(probe_id)
        if old_result is None:
            added.append(probe_id)
            continue
        before, after = old_result.status, new_result.status
        entry = DiffEntry(probe_id, new_result.title, before, after)
        if before == after:
            unchanged += 1
        elif after == YES and before in (NO, UNKNOWN, SKIP):
            unlocked.append(entry)
        elif before == YES and after in (NO, UNKNOWN):
            regressed.append(entry)
        else:
            changed_other.append(entry)
    for probe_id in old_map:
        if probe_id not in new_map:
            removed.append(probe_id)
    return {
        "unlocked": unlocked,
        "regressed": regressed,
        "changed_other": changed_other,
        "added": added,
        "removed": removed,
        "unchanged": unchanged,
    }


def diff_to_dict(diff):
    return {
        "unlocked": [e.to_dict() for e in diff["unlocked"]],
        "regressed": [e.to_dict() for e in diff["regressed"]],
        "changed_other": [e.to_dict() for e in diff["changed_other"]],
        "added": diff["added"],
        "removed": diff["removed"],
        "unchanged": diff["unchanged"],
    }

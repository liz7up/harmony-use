"""Probe execution, archiving, and community reporting."""

from __future__ import annotations

import os
import time
from pathlib import Path

import harmony_use
from harmony_use.probe.models import (
    SKIP,
    ProbeReport,
    ProbeResult,
    diff_reports,
    diff_to_dict,
    fingerprint_of,
)
from harmony_use.probe.probes import (
    HELPER_ENV,
    _is_dry_run,
    helper_availability,
    probe_level,
    probes_for_level,
)

LEVELS = ("L0", "L1", "L2")


def default_probe_dir():
    override = os.environ.get("HARMONY_PROBE_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "harmony-use" / "probes"


def run_probes(device, max_level="L0", helper=None, display_id=0):
    """Run all probes up to max_level. L1 probes share one helper session."""
    selected = probes_for_level(max_level)
    plain = [p for p in selected if probe_level(p) != "L1"]
    helper_probes = [p for p in selected if probe_level(p) == "L1"]

    report = ProbeReport(
        fingerprint=fingerprint_of(device),
        timestamp=time.time(),
        harmony_use_version=harmony_use.__version__,
    )
    for probe in plain:
        report.results.append(probe(device, {"display_id": display_id, "helper": helper}))

    if helper_probes:
        report.results.extend(
            _run_helper_session(device, helper_probes, helper, display_id)
        )
    return report


def _run_helper_session(device, helper_probes, helper, display_id):
    ctx = {"display_id": display_id, "helper": helper}
    spec = helper or os.environ.get(HELPER_ENV) or ""
    if spec:
        ctx["helper"] = spec
    if _is_dry_run(device):
        return [probe(device, ctx) for probe in helper_probes]
    bundle, ability, problem = helper_availability(device, ctx)
    if problem:
        # Degrade every L1 probe to SKIP without launching anything.
        return [ProbeResult(*probe.meta, SKIP, problem) for probe in helper_probes]

    was_running = any(
        w.name.startswith(bundle.split(".")[-1]) or bundle in (w.name or "")
        for w in device.windows()
    )
    device.launch_app(bundle, ability_name=ability)
    time.sleep(2.0)
    ctx["helper_ready"] = True
    results = []
    try:
        for probe in helper_probes:
            results.append(probe(device, ctx))
    finally:
        if not was_running:
            try:
                device.stop_app(bundle)
            except Exception:
                pass
    return results


def save_report(report, directory=None):
    directory = Path(directory) if directory else default_probe_dir()
    directory.mkdir(parents=True, exist_ok=True)
    fp = report.fingerprint
    build = (fp.get("os_name") or "unknown-build").replace(" ", "_")[:60]
    model = (fp.get("model") or "unknown-model")[:30]
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(report.timestamp))
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in f"{model}_{build}")
    path = directory / f"probe_{safe}_{stamp}.json"
    report.save(path)
    return path


def compare_reports(old_path, new_path):
    return diff_reports(ProbeReport.load(old_path), ProbeReport.load(new_path))


def format_table(report):
    lines = []
    fp = report.fingerprint
    lines.append(
        f"build: {fp.get('model','?')} / {fp.get('os_name','?')} / api {fp.get('api_version','?')}"
    )
    if fp.get("transport"):
        if fp.get("fallback_reason"):
            lines.append(
                f"transport: {fp['transport']} (fallback: {fp['fallback_reason']})"
            )
        else:
            lines.append(f"transport: {fp['transport']}")
    width = max((len(r.probe_id) for r in report.results), default=10)
    for r in report.results:
        mark = {"yes": "+", "no": "-", "unknown": "?", "skip": "."}.get(r.status, "?")
        lines.append(f"[{mark}] {r.probe_id:<{width}}  {r.status:<8} {r.evidence[:90]}")
    return "\n".join(lines)


def format_diff(diff):
    def rows(entries):
        return [
            f"  {e.probe_id}: {e.before} -> {e.after}" for e in entries
        ]

    out = []
    if diff["unlocked"]:
        out.append("NEWLY UNLOCKED:")
        out += rows(diff["unlocked"])
    if diff["regressed"]:
        out.append("REGRESSED:")
        out += rows(diff["regressed"])
    if diff["changed_other"]:
        out.append("OTHER CHANGES:")
        out += rows(diff["changed_other"])
    if diff["added"]:
        out.append("added probes: " + ", ".join(diff["added"]))
    if diff["removed"]:
        out.append("removed probes: " + ", ".join(diff["removed"]))
    if not out:
        out.append(f"no capability changes ({diff['unchanged']} probes unchanged)")
    else:
        out.append(f"({diff['unchanged']} probes unchanged)")
    return "\n".join(out)


def format_community_report(report):
    """Render a paste-ready markdown block for community capability aggregation."""
    fp = report.fingerprint
    displays = fp.get("displays") or []
    geometry = "; ".join(
        f"{d.get('width')}x{d.get('height')}@{d.get('density')}" for d in displays
    ) or "n/a"
    lines = [
        "### harmony-use probe report",
        "",
        f"- device: `{fp.get('model','?')}` ({fp.get('device_type','?')})",
        f"- os: `{fp.get('os_name','?')}` api `{fp.get('api_version','?')}`",
        f"- display: {geometry}",
        f"- harmony-use: {report.harmony_use_version}",
        f"- date: {fp.get('captured_at','?')}",
        "",
        "| probe | level | status |",
        "|---|---|---|",
    ]
    for r in report.results:
        # Raw evidence can include device output, clipboard metadata or user text.
        lines.append(f"| {r.probe_id} | {r.level} | {r.status} |")
    lines.append("")
    lines.append("Generated with `harmony-use probe --report`")
    return "\n".join(lines)


def diff_to_jsonable(diff):
    return diff_to_dict(diff)

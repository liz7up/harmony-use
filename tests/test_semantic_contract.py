"""Frozen JSON contract, reason code, and redaction tests."""

import json
import unittest

from harmony_use.errors import (
    ActionError,
    AssertionFailedError,
    CommandExecutionError,
    DeviceNotFoundError,
    ObservationError,
    redact_error_summary,
)
from harmony_use.semantic.results import (
    ClickResult,
    ExpectResult,
    FillResult,
    FindResult,
    ScrollResult,
    SemanticReason,
    WaitResult,
)


class SemanticContractTests(unittest.TestCase):
    def test_all_required_reason_codes_exist(self):
        expected = {
            "invalid_argument",
            "transport_error",
            "invalid_layout",
            "scope_mismatch",
            "scope_not_ready",
            "missing_attribute",
            "inconsistent_observation",
            "element_not_found",
            "ambiguous",
            "not_actionable",
            "out_of_bounds",
            "occluded",
            "target_replaced",
            "timeout",
            "assertion_failed",
            "blocked_action",
            "human_intervention",
            "dispatch_unknown",
            "post_guard_failed",
            "already_matched",
            "unsupported_control",
            "replace_unsupported",
            "focus_lost",
            "echo_mismatch",
            "unverified",
            "clipboard_unconfigured",
            "clipboard_disabled",
            "helper_missing",
            "receipt_mismatch",
            "clipboard_changed",
            "clipboard_unknown",
            "restore_pending",
            "no_progress",
            "cycle_detected",
            "coverage_unknown",
            "max_steps_exhausted",
            "container_lost",
            "unstable_layout",
        }
        actual = {r.value for r in SemanticReason}
        self.assertTrue(expected <= actual)

    def test_frozen_result_envelopes_and_null_semantics(self):
        samples = [
            FindResult(
                ok=True,
                operation="find",
                reason=None,
                phase="done",
                attempts=1,
                elapsed_ms=12,
                match_count=1,
                locator_keys=["text", "display_id", "merge_windows"],
                total_count=1,
                truncated=False,
                matches=[],
            ),
            WaitResult(
                ok=False,
                operation="wait_for",
                reason="timeout",
                phase="locate",
                verified=False,
                attempts=3,
                elapsed_ms=500,
                match_count=0,
                locator_keys=["resource_id", "display_id", "merge_windows"],
                state="present",
                matched=False,
            ),
            ExpectResult(
                ok=False,
                operation="expect",
                reason="scope_not_ready",
                phase="observe",
                verified=None,
                attempts=1,
                elapsed_ms=10,
                match_count=None,
                locator_keys=["text", "display_id", "bundle_name", "merge_windows"],
                state="absent",
                matched=False,
            ),
            ClickResult(
                ok=True,
                operation="click",
                reason=None,
                phase="done",
                dispatch="dispatched",
                verified=False,
                attempts=1,
                elapsed_ms=42,
                match_count=1,
                locator_keys=["text", "display_id", "merge_windows"],
                point={"x": 100, "y": 200, "display_id": 0},
            ),
            FillResult(
                ok=False,
                operation="fill",
                reason="restore_pending",
                phase="restore",
                dispatch="dispatched",
                verified=False,
                requires_user_action=True,
                attempts=1,
                elapsed_ms=120,
                match_count=1,
                locator_keys=["resource_id", "display_id", "merge_windows"],
                changed=None,
                mode="paste_restore",
                effective_mode="paste_restore",
                clipboard="manual",
                submitted=False,
                guidance="Restore clipboard manually",
            ),
            ScrollResult(
                ok=False,
                operation="scroll_into_view",
                reason="no_progress",
                phase="scroll",
                dispatch="dispatched",
                verified=False,
                attempts=2,
                elapsed_ms=800,
                match_count=0,
                locator_keys=["text", "display_id", "merge_windows"],
                found=False,
                steps=2,
                method="swipe",
                direction="down",
            ),
        ]
        required_keys = {
            "ok",
            "operation",
            "reason",
            "phase",
            "dispatch",
            "verified",
            "requires_user_action",
            "attempts",
            "elapsed_ms",
            "match_count",
            "locator_keys",
        }
        for sample in samples:
            d = json.loads(json.dumps(sample.to_dict()))
            self.assertTrue(required_keys <= set(d.keys()))

    def test_redaction_of_uiinput_text_and_semantic_errors(self):
        canary = "CANARY_SECRET_VALUE_991"
        err = CommandExecutionError(
            f"remote command failed: uitest uiInput text {canary} 0",
            command=f"uitest uiInput text {canary} 0",
            returncode=1,
            stdout=canary,
            stderr=canary,
        )
        self.assertNotIn(canary, err.diagnostic())
        self.assertNotIn(canary, redact_error_summary(err))
        dev_err = DeviceNotFoundError(f"target {canary} not found")
        self.assertNotIn(canary, redact_error_summary(dev_err))

        for exc_cls in (AssertionFailedError, ActionError, ObservationError):
            res = WaitResult(
                ok=False,
                operation="expect",
                reason="assertion_failed",
                phase="verify",
                locator_keys=["text", "bundle_name"],
            )
            exc = exc_cls(res)
            self.assertEqual(exc.result, res)
            self.assertNotIn(canary, str(exc))

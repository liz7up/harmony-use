"""Unit tests for Locator query semantics and independent QueryTree."""

import json
import unittest
from unittest import mock

from harmony_use import HarmonyDevice, LocatorSpec
from harmony_use.errors import HarmonyUseError, ValidationError
from harmony_use.perception.a11y import parse_query_tree
from tests.mock_transport import MockTransport


def _node(
    element_type="Button",
    *,
    text=None,
    content=None,
    description="",
    hint="",
    resource_id="",
    bounds="[10,10][110,60]",
    visible="true",
    enabled="true",
    clickable="false",
    scrollable="false",
    bundle_name="",
    window_id="",
    display_id="",
    children=None,
    extra=None,
):
    attrs = {"type": element_type, "bounds": bounds}
    if text is not None:
        attrs["text"] = text
    if content is not None:
        attrs["content"] = content
    if description:
        attrs["description"] = description
    if hint:
        attrs["hint"] = hint
    if resource_id:
        attrs["id"] = resource_id
    if visible is not None:
        attrs["visible"] = visible
    if enabled is not None:
        attrs["enabled"] = enabled
    if clickable is not None:
        attrs["clickable"] = clickable
    if scrollable is not None:
        attrs["scrollable"] = scrollable
    if bundle_name:
        attrs["bundleName"] = bundle_name
    if window_id != "":
        attrs["hostWindowId"] = str(window_id)
    if display_id != "":
        attrs["displayId"] = str(display_id)
    if extra:
        attrs.update(extra)
    return {"attributes": attrs, "children": children or []}


def _shell_wrap(*roots):
    return {
        "attributes": {
            "type": "",
            "bounds": "[0,0][0,0]",
            "opacity": "",
            "hostWindowId": "",
            "displayId": "",
        },
        "children": list(roots),
    }


class LocatorSpecTests(unittest.TestCase):
    def test_validation_zero_io_and_json_roundtrip(self):
        transport = MockTransport()
        device = HarmonyDevice(transport)
        loc = device.locator(
            text="确定按钮",
            exact=True,
            bundle_name="test.app",
            window_id=72,
            clickable=True,
        )
        self.assertEqual(transport.calls, [])
        payload = loc.to_dict()
        self.assertEqual(payload["text"], "确定按钮")
        self.assertTrue(payload["exact"])
        self.assertFalse(payload["merge_windows"])
        roundtrip = LocatorSpec.from_dict(json.loads(json.dumps(payload)))
        self.assertEqual(roundtrip, loc.spec)
        self.assertEqual(transport.calls, [])

    def test_default_merge_windows_depends_on_scope(self):
        unscoped = LocatorSpec.create(text="OK")
        self.assertTrue(unscoped.merge_windows)
        self.assertNotIn("exact", LocatorSpec.create(resource_id="btn").to_dict())
        self.assertFalse(LocatorSpec.create(text="OK", bundle_name="a.app").merge_windows)
        self.assertFalse(LocatorSpec.create(text="OK", window_id=72).merge_windows)
        self.assertTrue(
            LocatorSpec.create(text="OK", window_id=72, merge_windows=True).merge_windows
        )

    def test_rejects_invalid_specs(self):
        bad_specs = [
            {},
            {"text": "   "},
            {"resource_id": ""},
            {"element_type": "Button", "exact": True},
            {"element_type": "Button", "exact": False},
            {"text": "OK", "exact": "true"},
            {"text": "OK", "unknown_key": 1},
            {"text": "OK", "window_id": 0},
            {"text": "OK", "window_id": -5},
            {"text": "OK", "window_id": True},
            {"text": "OK", "display_id": -1},
            {"text": "OK", "display_id": False},
            {"text": "OK", "clickable": "true"},
            {"text": "OK", "scrollable": 1},
        ]
        for kwargs in bad_specs:
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                LocatorSpec.from_dict(kwargs)


class QueryTreeAndScopeTests(unittest.TestCase):
    def setUp(self):
        self.transport = MockTransport()
        self.device = HarmonyDevice(self.transport)

    def test_query_tree_preserves_containers_disabled_duplicates_and_201st_node(self):
        rows = [
            _node(
                "ListItem",
                text="Row",
                resource_id=f"row_{i}",
                bounds=f"[0,{i * 10}][200,{i * 10 + 9}]",
            )
            for i in range(205)
        ]
        col = _node(
            "Column",
            resource_id="col_container",
            clickable="false",
            bounds="[0,0][500,500]",
            children=rows,
        )
        disabled = _node(
            "Button",
            text="DisabledBtn",
            enabled="false",
            clickable="true",
            bounds="[10,10][110,60]",
        )
        same_bounds_a = _node("Button", text="One", bounds="[10,10][110,60]")
        same_bounds_b = _node("Button", text="Two", bounds="[10,10][110,60]")
        hidden = _node("Button", text="HiddenBtn", visible="false", bounds="[10,10][110,60]")
        zero_area = _node("Button", text="ZeroBtn", bounds="[10,10][10,10]")
        empty_text_with_content = _node(
            "Text", text="", content="FallbackContent", bounds="[10,10][110,60]"
        )
        raw = _shell_wrap(
            _node(
                "root",
                bundle_name="test.app",
                window_id=72,
                display_id=0,
                bounds="[0,0][1000,1000]",
                children=[
                    col,
                    disabled,
                    same_bounds_a,
                    same_bounds_b,
                    hidden,
                    zero_area,
                    empty_text_with_content,
                ],
            )
        )
        with mock.patch("tests.mock_transport.LAYOUT", raw):
            # v0.3 ui_tree caps at 200 and excludes disabled
            v3_tree = self.device.ui_tree()
            self.assertLessEqual(len(v3_tree.elements), 200)

            # Locator sees >200 nodes, disabled, non-actionable Column, and same-bounds siblings
            self.assertEqual(
                self.device.locator(resource_id="row_204", bundle_name="test.app").count(),
                1,
            )
            self.assertEqual(
                self.device.locator(resource_id="col_container", bundle_name="test.app").count(),
                1,
            )
            self.assertEqual(
                self.device.locator(text="DisabledBtn", bundle_name="test.app").count(),
                1,
            )
            self.assertEqual(
                self.device.locator(text="One", bundle_name="test.app").count(), 1
            )
            self.assertEqual(
                self.device.locator(text="Two", bundle_name="test.app").count(), 1
            )
            self.assertEqual(
                self.device.locator(text="HiddenBtn", bundle_name="test.app").count(), 0
            )
            self.assertEqual(
                self.device.locator(text="ZeroBtn", bundle_name="test.app").count(), 0
            )
            self.assertEqual(
                self.device.locator(text="FallbackContent", bundle_name="test.app").count(),
                1,
            )

        qtree = parse_query_tree(raw)
        col_node = next(n for n in qtree.nodes if n.resource_id == "col_container")
        row_node = next(n for n in qtree.nodes if n.resource_id == "row_204")
        self.assertIn(col_node, qtree.ancestors(row_node.node_index))
        empty_node = next(n for n in qtree.nodes if n.content == "FallbackContent")
        self.assertEqual(empty_node.text, "")
        self.assertIn("text", empty_node.present_attrs)
        self.assertNotIn("editable", empty_node.present_attrs)

    def test_merged_windows_boundary_and_scope_not_ready(self):
        # Cross-window child must not inherit parent bundle; neighbor window filtered out.
        other_win = _node(
            "root",
            bundle_name="other.app",
            window_id=99,
            display_id=0,
            bounds="[0,0][500,500]",
            children=[_node("Button", text="Target", bounds="[10,10][100,50]")],
        )
        target_win = _node(
            "root",
            bundle_name="test.app",
            window_id=72,
            display_id=0,
            bounds="[0,0][500,500]",
            children=[_node("Button", text="Inside", bounds="[10,10][100,50]")],
        )
        raw = _shell_wrap(other_win, target_win)
        with mock.patch("tests.mock_transport.LAYOUT", raw):
            # Target exists only in other.app/99, so test.app/72 count is 0
            self.assertEqual(
                self.device.locator(
                    text="Target", bundle_name="test.app", window_id=72, merge_windows=True
                ).count(),
                0,
            )
            # If requested bundle is missing entirely from layout -> scope_not_ready
            with self.assertRaisesRegex(HarmonyUseError, "scope_not_ready"):
                self.device.locator(
                    text="Target", bundle_name="missing.app", window_id=123
                ).count()

    def test_single_shell_node_and_wrong_display_fail_appropriately(self):
        shell_only = _shell_wrap()
        with mock.patch("tests.mock_transport.LAYOUT", shell_only):
            with self.assertRaisesRegex(HarmonyUseError, "scope_not_ready"):
                self.device.locator(text="OK", bundle_name="test.app").count()

        wrong_display = _shell_wrap(
            _node(
                "root",
                bundle_name="test.app",
                window_id=72,
                display_id=1,
                bounds="[0,0][500,500]",
                children=[_node("Button", text="OK", bounds="[10,10][100,50]")],
            )
        )
        with mock.patch("tests.mock_transport.LAYOUT", wrong_display):
            with self.assertRaisesRegex(HarmonyUseError, "scope_mismatch"):
                self.device.locator(text="OK", display_id=0, bundle_name="test.app").count()

    def test_missing_display_id_uses_dms_and_wms_and_allows_floating_window(self):
        # Node omits displayId, floating window_id=888 has no WMS row -> allowed
        floating = _shell_wrap(
            _node(
                "root",
                bundle_name="test.app",
                window_id=888,
                bounds="[0,0][300,300]",
                children=[_node("Button", text="FloatBtn", bounds="[10,10][100,50]")],
            )
        )
        with mock.patch("tests.mock_transport.LAYOUT", floating):
            self.assertTrue(
                self.device.locator(
                    text="FloatBtn", display_id=0, bundle_name="test.app", window_id=888
                ).present
            )
            # Requesting non-existent display 9 -> scope_mismatch
            with self.assertRaisesRegex(HarmonyUseError, "scope_mismatch"):
                self.device.locator(text="FloatBtn", display_id=9).count()

    def test_find_does_not_mutate_last_ui_tree_refs(self):
        self.device.ui_tree()
        before_tree = self.device._last_ui_tree
        res = self.device.locator(text="OK").find(limit=5)
        self.assertTrue(res.ok)
        self.assertEqual(res.total_count, 1)
        self.assertIs(self.device._last_ui_tree, before_tree)

    def test_find_one_budget_for_dump_and_transfer(self):
        from harmony_use.errors import CommandExecutionError, ObservationError
        from harmony_use.semantic.results import Deadline
        from tests.test_locator_fill import FakeClock

        clock = FakeClock()
        shell, recv = self.transport.shell, self.transport.recv_file

        def delay(t):
            if t < 0.7:
                clock.sleep(t)
                raise CommandExecutionError("timed out", timed_out=True)
            clock.sleep(0.7)

        def delayed_shell(argv, **kw):
            if "dumpLayout" in argv:
                delay(kw["timeout"])
            return shell(argv, **kw)

        def delayed_recv(*a, **kw):
            delay(kw["timeout"])
            return recv(*a, **kw)

        with mock.patch.object(self.transport, "shell", side_effect=delayed_shell), mock.patch.object(
            self.transport, "recv_file", side_effect=delayed_recv
        ), mock.patch("harmony_use.semantic.locator.Deadline", side_effect=lambda t: Deadline(t, clock=clock)):
            with self.assertRaises(ObservationError) as ctx:
                self.device.locator(text="OK").find(timeout_s=1.0)
            self.assertEqual(ctx.exception.result.reason, "timeout")
            self.assertLessEqual(ctx.exception.result.elapsed_ms, 1000)

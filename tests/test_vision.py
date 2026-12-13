import io
import unittest
from unittest import mock

from harmony_use.device import HarmonyDevice
from harmony_use.errors import HarmonyUseError
from harmony_use.models import CoordinateMapper, Rect, UIElement, UITree
from harmony_use.perception import vision
from harmony_use.perception.vision import (
    annotate_screenshot,
    compute_image_diff,
    crop_screenshot,
)

from tests.vision_helpers import ValidImageTransport, image_bytes, make_shot, make_tree

try:
    import PIL  # noqa: F401

    PIL_AVAILABLE = True
except ImportError:
    PIL_AVAILABLE = False


class VisionTests(unittest.TestCase):
    def test_coordinate_mapper_offset_roundtrip_and_clamping(self):
        mapper = CoordinateMapper(1000, 500, 500, 250, offset_x=200, offset_y=100)
        self.assertEqual(mapper.to_physical(100, 50), (400, 200))
        self.assertEqual(mapper.to_logical(400, 200), (100, 50))
        self.assertEqual(mapper.to_physical(-100, 9999), (200, 599))
        self.assertEqual(mapper.to_logical(0, 9999), (0, 249))

    @unittest.skipUnless(PIL_AVAILABLE, "Pillow unavailable")
    def test_annotate_screenshot_jpeg_refs_and_legend(self):
        annotated = annotate_screenshot(make_shot(), make_tree(), max_elements=2)
        self.assertTrue(annotated.screenshot.data.startswith(b"\xff\xd8"))
        self.assertEqual(annotated.drawn_refs, [1, 2])
        self.assertIn("[1] Button", annotated.legend_text)
        self.assertIn("clickable", annotated.legend_text)
        self.assertNotIn("[3] Text", annotated.legend_text)
        self.assertEqual(annotated.to_dict()["element_count"], 3)
        interactive = annotate_screenshot(
            make_shot(), make_tree(), only_interactive=True
        )
        self.assertNotIn(3, interactive.drawn_refs)

    def test_annotate_missing_pillow_error(self):
        real_import = __import__

        def blocked(name, *args, **kwargs):
            if name.startswith("PIL"):
                raise ImportError("no pillow")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=blocked):
            with self.assertRaisesRegex(HarmonyUseError, r"harmony-use\[vision\]"):
                vision._require_pillow()

    @unittest.skipUnless(PIL_AVAILABLE, "Pillow unavailable")
    def test_crop_logical_and_physical_offset_mapper(self):
        shot = make_shot()
        cropped = crop_screenshot(
            shot, 32, 20, 100, 50, coord_space="screenshot", max_width=None
        )
        self.assertEqual((cropped.width, cropped.height), (100, 50))
        self.assertEqual((cropped.mapper.offset_x, cropped.mapper.offset_y), (320, 200))
        self.assertEqual(
            (cropped.mapper.physical_width, cropped.mapper.physical_height), (1000, 500)
        )
        physical = crop_screenshot(
            shot, 320, 200, 1000, 500, coord_space="physical", max_width=None
        )
        self.assertEqual((physical.width, physical.height), (100, 50))
        self.assertEqual(
            (physical.mapper.offset_x, physical.mapper.offset_y), (320, 200)
        )

    @unittest.skipUnless(PIL_AVAILABLE, "Pillow unavailable")
    def test_physical_crop_partially_offscreen_has_zero_mapper_drift(self):
        cropped = crop_screenshot(
            make_shot(),
            -100,
            100,
            500,
            300,
            coord_space="physical",
            max_width=None,
        )
        self.assertEqual((cropped.width, cropped.height), (40, 30))
        self.assertEqual((cropped.mapper.offset_x, cropped.mapper.offset_y), (0, 100))
        self.assertEqual(
            (cropped.mapper.physical_width, cropped.mapper.physical_height),
            (400, 300),
        )
        self.assertEqual(cropped.mapper.to_physical(0, 0), (0, 100))

    @unittest.skipUnless(PIL_AVAILABLE, "Pillow unavailable")
    def test_annotated_only_interactive_expands_tree_budget(self):
        device = HarmonyDevice(ValidImageTransport())
        elements = [
            UIElement(
                index,
                "Text",
                f"noise {index}",
                "",
                "",
                "",
                Rect(10, 10 + index, 20, 10),
                False,
                False,
                False,
                False,
                False,
                True,
                False,
                False,
            )
            for index in range(1, 8)
        ]
        elements.append(
            UIElement(
                99,
                "Button",
                "Late",
                "",
                "",
                "late",
                Rect(100, 100, 100, 50),
                True,
                False,
                False,
                False,
                False,
                True,
                False,
                False,
            )
        )
        tree = UITree(elements, "com.example", 0, len(elements))
        calls = []

        def fake_ui_tree(**kwargs):
            calls.append(kwargs)
            return tree

        device.ui_tree = fake_ui_tree
        annotated = device.annotated_screenshot(max_elements=1, only_interactive=True)
        self.assertEqual(annotated.drawn_refs, [99])
        self.assertGreaterEqual(calls[0]["max_elements"], 200)

    def test_compute_image_diff_and_missing_fallback(self):
        first = image_bytes()
        second = image_bytes(marker=(0, 0, 100, 100))
        self.assertEqual(compute_image_diff(first, first), 0.0)
        if PIL_AVAILABLE:
            self.assertGreater(compute_image_diff(first, second), 0.0)
        real_import = __import__

        def blocked(name, *args, **kwargs):
            if name.startswith("PIL"):
                raise ImportError("no pillow")
            return real_import(name, *args, **kwargs)

        with mock.patch("builtins.__import__", side_effect=blocked):
            self.assertEqual(compute_image_diff(b"a", b"a"), 0.0)
            self.assertEqual(compute_image_diff(b"a", b"b"), 1.0)

    @unittest.skipUnless(PIL_AVAILABLE, "Pillow unavailable")
    def test_wait_for_change_detects_and_preserves_mapper(self):
        device = HarmonyDevice(ValidImageTransport())
        first = make_shot(image_bytes(size=(3120, 2080)))
        changed = make_shot(image_bytes(size=(3120, 2080), marker=(0, 0, 100, 100)))
        shots = iter([first, first, changed])
        with mock.patch.object(
            device, "screenshot", side_effect=lambda **kwargs: next(shots)
        ):
            with mock.patch("time.sleep", return_value=None):
                result = device.wait_for_change(
                    timeout_s=1, interval_s=0.01, threshold=0.001
                )
        self.assertTrue(result.changed)
        self.assertEqual(result.polls, 3)
        device._last_mappers[0] = CoordinateMapper(3120, 2080, 1280, 853)
        with mock.patch.object(device, "screenshot", return_value=first):
            with mock.patch("time.sleep", return_value=None):
                timeout = device.wait_for_change(
                    timeout_s=0.02, interval_s=0.01, threshold=0.001
                )
        self.assertFalse(timeout.changed)
        self.assertEqual(device._last_mappers[0].logical_width, 1280)


if __name__ == "__main__":
    unittest.main()

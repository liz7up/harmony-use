import unittest

from harmony_use.actions.keycodes import list_keycodes, parse_key_combo, resolve_keycode
from harmony_use.errors import ValidationError


class KeycodeTests(unittest.TestCase):
    def test_aliases_digits_letters_functions(self):
        self.assertEqual(resolve_keycode("ctrl"), 2072)
        self.assertEqual(resolve_keycode("control"), 2072)
        self.assertEqual(resolve_keycode("meta"), 2076)
        self.assertEqual(resolve_keycode("enter"), 2054)
        self.assertEqual(resolve_keycode("0"), 2000)
        self.assertEqual(resolve_keycode("9"), 2009)
        self.assertEqual(resolve_keycode("a"), 2017)
        self.assertEqual(resolve_keycode("z"), 2042)
        self.assertEqual(resolve_keycode("f1"), 2090)
        self.assertEqual(resolve_keycode("f12"), 2101)
        self.assertEqual(resolve_keycode("numpad_9"), 2112)

    def test_combos(self):
        self.assertEqual(parse_key_combo("PageDown"), [2069])
        self.assertEqual(parse_key_combo("ctrl+PageUp"), [2072, 2068])
        self.assertEqual(parse_key_combo("ctrl+shift+p"), [2072, 2047, 2032])
        self.assertEqual(parse_key_combo("ctrl++"), [2072, 2066])
        self.assertEqual(parse_key_combo("+"), [2066])
        self.assertEqual(parse_key_combo(["shift", "tab"]), [2047, 2049])
        self.assertEqual(parse_key_combo("shift tab"), [2047, 2049])
        self.assertEqual(parse_key_combo(2054), [2054])

    def test_numeric_strings_and_raw_ints(self):
        self.assertEqual(resolve_keycode("2054"), 2054)
        self.assertEqual(resolve_keycode("18"), 18)
        self.assertEqual(resolve_keycode("0"), 2000)
        self.assertEqual(resolve_keycode(3999), 3999)
        with self.assertRaises(ValidationError):
            resolve_keycode(-1)
        with self.assertRaises(ValidationError):
            resolve_keycode(True)
        with self.assertRaises(ValidationError):
            resolve_keycode("99999")

    def test_invalid(self):
        with self.assertRaises(ValidationError):
            resolve_keycode("notakey")
        with self.assertRaises(ValidationError):
            parse_key_combo("")

    def test_list(self):
        self.assertIn("ctrl", list_keycodes())


if __name__ == "__main__":
    unittest.main()

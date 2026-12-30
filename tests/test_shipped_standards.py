"""The standards files that ship with the app: every row must be safe to act on."""

import os
import sys
import unittest
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)

import rdm_reset  # noqa: E402


class ShippedStandards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.modes = rdm_reset.load_table(os.path.join(REPO, "personalities.csv"))
        cls.settings = rdm_reset.load_settings(os.path.join(REPO, "settings.csv"))

    def test_every_model_has_exactly_one_default(self):
        for key, row in rdm_reset.model_defaults(self.modes).items():
            self.assertIsInstance(row, rdm_reset.ModeRow, f"{key[0]:04X}:{key[1]:04X}")

    def test_mode_numbers_and_sizes(self):
        numbers = defaultdict(list)
        for r in self.modes:
            numbers[r.key].append(r.personality)
            self.assertTrue(r.footprint is None or 0 <= r.footprint <= 512, r)
            self.assertTrue(r.description.isprintable(), r)
            self.assertTrue(r.notes, r)  # where it came from
        for key, found in numbers.items():
            self.assertEqual(len(found), len(set(found)), f"{key[0]:04X}:{key[1]:04X} lists a mode twice")
            self.assertGreaterEqual(min(found), 1)

    def test_settings_are_in_range_and_belong_to_a_known_model(self):
        models = {r.key for r in self.modes}
        seen = set()
        for r in self.settings:
            self.assertIn(r.key, models, r)
            self.assertNotIn((r.key, r.pid), seen, r)
            seen.add((r.key, r.pid))
            if not r.is_factory_reset and r.standard_value is not None:
                self.assertTrue(r.minimum <= r.standard_value <= r.maximum, r)

    def test_learned_blb_is_untouched(self):
        default = rdm_reset.model_defaults(self.modes)[(0x3806, 0x07E6)]
        self.assertEqual((default.personality, default.footprint, default.description), (1, 55, "55CH"))


if __name__ == "__main__":
    unittest.main()

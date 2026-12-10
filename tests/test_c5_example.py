from pathlib import Path
from unittest import TestCase

from modules.m8_cae_prep.ccx_runner import parse_ccx_dat


class TestC5Example(TestCase):
    def test_synthetic_fixture_distinguishes_working_and_unloaded_output(self):
        fixture = Path(__file__).resolve().parents[1] / "examples/c5/working-load-synthetic.dat"
        frequencies, displacement, stress, plastic_strain = parse_ccx_dat(fixture)
        self.assertEqual(frequencies, [])
        self.assertEqual(displacement, (-0.002449325, 0.0000003255491, -0.007019651))
        self.assertAlmostEqual(stress, 72.67)
        self.assertIsNone(plastic_strain)

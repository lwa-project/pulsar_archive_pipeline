import unittest

import numpy as np

from crab_baseline import normalize_timeseries


class TestCrabBaseline(unittest.TestCase):
    def test_offset_and_drift(self):
        # Full search window and the DC level and noise reported in #5.
        n = 131072
        rng = np.random.default_rng(5)
        noise = rng.standard_normal(n)
        data = (42979 + 631 * noise).astype(np.float32)
        normalize_timeseries(data)
        self.assertLess(abs(data.sum()) / np.sqrt(n), 4)
        self.assertAlmostEqual(data.std(), 1, delta=0.02)

        # A global mean subtraction would leave the slopes in place.
        drift = np.tile(np.linspace(-3, 3, n // 4), 4)
        drifting = (42979 + 631 * (noise + drift)).astype(np.float32)
        normalize_timeseries(drifting)
        np.testing.assert_allclose(drifting, data, atol=0.001)

    def test_pulses_do_not_set_the_noise_scale(self):
        rng = np.random.default_rng(42)
        data = rng.standard_normal(32768).astype(np.float32)
        data[1000:1010] += 1000
        normalize_timeseries(data)
        self.assertAlmostEqual(data[2000:].std(), 1, delta=0.03)
        self.assertGreater(data[1000:1010].min(), 950)

    def test_broad_scattered_pulse_survives(self):
        rng = np.random.default_rng(12)
        t = np.maximum(np.arange(65536) - 24576, 0)
        pulse = t**0.4 * np.exp(-t / 3200)
        pulse /= pulse.max()
        data = (42979 + 631 * (rng.standard_normal(len(t)) + pulse)).astype(np.float32)
        normalize_timeseries(data)
        window = pulse > 0.0001
        snr = data[window].sum() / np.sqrt(window.sum())
        self.assertGreater(snr, 10)

    def test_padding_and_partial_blocks(self):
        rng = np.random.default_rng(15)
        data = np.full(80000, -1e6, dtype=np.float32)
        data[100:33000] = rng.normal(1000, 2, 32900)
        data[35000:76000] = rng.normal(20000, 20, 41000)
        normalize_timeseries(data, [(100, 32999), (35000, 75999), (79999, 79999)])
        for span in (data[100:33000], data[35000:76000]):
            self.assertAlmostEqual(span.mean(), 0, delta=0.03)
            self.assertAlmostEqual(span.std(), 1, delta=0.03)
        for gap in (data[:100], data[33000:35000], data[76000:]):
            np.testing.assert_array_equal(gap, 0)

    def test_isolated_bad_samples_do_not_erase_the_block(self):
        rng = np.random.default_rng(7)
        data = rng.normal(42979, 631, 32768).astype(np.float32)
        data[100:103] = [np.nan, np.inf, -np.inf]
        data[103] += 20 * 631
        normalize_timeseries(data)
        np.testing.assert_array_equal(data[100:103], 0)
        self.assertGreater(data[103], 15)
        self.assertAlmostEqual(data[104:].std(), 1, delta=0.03)

    def test_degenerate_blocks(self):
        for value in (0, 42979, np.nan, np.inf):
            data = np.full(32768, value, dtype=np.float32)
            normalize_timeseries(data)
            np.testing.assert_array_equal(data, 0)

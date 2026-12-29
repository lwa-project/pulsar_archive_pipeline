"""Baseline and noise estimation for the scattered-pulse search."""

import numpy as np
from scipy.stats import siegelslopes


def normalize_timeseries(data, onoff=None):
    """Detrend and scale a PRESTO time series in place, preserving sample indices.

    PRESTO on/off pairs give inclusive ranges of real data. Keep padding out
    of both estimates and leave it at zero in the normalized series.
    """
    if onoff is None:
        onoff = [(0, len(data) - 1)]
    start = 0
    for first, last in onoff:
        data[start:first] = 0
        start = last + 1
        span = data[first:start]
        # About ten times the longest scattering time (3200 samples).
        # Share any remainder across blocks to avoid a tiny final fit.
        for block in np.array_split(span, max(1, round(len(span) / 32768))):
            _normalize_block(block)
    data[start:] = 0


def _normalize_block(block):
    # Exclude non-finite samples without closing gaps in the time axis.
    samples = np.flatnonzero(np.isfinite(block))
    x = block[samples].astype(np.float64)
    block.fill(0)
    if len(x) < 64:
        return

    # A bright, broad pulse can pull a least-squares line well above the
    # background. Fit a robust line to 64 local means, keeping the cost of
    # the repeated-median slope independent of the number of samples.
    floor = np.finfo(float).eps * np.max(np.abs(x))
    edges = np.linspace(0, len(x), 65, dtype=int)
    centers = np.add.reduceat(samples, edges[:-1]) / np.diff(edges)
    means = np.add.reduceat(x, edges[:-1]) / np.diff(edges)
    slope, intercept = siegelslopes(means, centers)
    x -= intercept + slope * samples

    # As in single_pulse_search.py, estimate sigma from the central 95%
    # and correct for trimming Gaussian noise. Keep the pulses themselves.
    trim = len(x) // 40
    central = np.sort(x)[trim:-trim]
    sigma = 1.148 * np.sqrt(np.mean(central**2))
    if sigma > floor:
        block[samples] = x / sigma

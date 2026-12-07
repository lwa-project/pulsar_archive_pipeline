"""
Check that prepdata finished writing a time series.

Usage: check_prepdata_result.py <output name without suffix>

prepdata writes a preliminary .inf when it starts and rewrites it when it
finishes, with the final number of samples, padding included.  A finished run
therefore has a .dat of exactly 4 bytes (one float32) per sample listed in the
.inf.  A run that died partway leaves a shorter .dat, and a run that died while
padding leaves a longer one, so both fail the check.
"""

from __future__ import print_function

import os
import sys

basename = sys.argv[1]
datname = basename + '.dat'
infname = basename + '.inf'

nsamples = None
try:
    with open(infname, 'r') as fh:
        for line in fh:
            if line.find('Number of bins in the time series') != -1:
                try:
                    nsamples = int(line.split('=')[-1])
                except ValueError:
                    pass
except IOError:
    print("%s is missing" % infname)
    sys.exit(1)

if nsamples is None or nsamples <= 0:
    print("%s has no sample count" % infname)
    sys.exit(1)

try:
    size = os.path.getsize(datname)
except OSError:
    print("%s is missing" % datname)
    sys.exit(1)

expected = 4 * nsamples
print("%s: %i bytes, expected %i" % (datname, size, expected))
if size != expected:
    sys.exit(1)

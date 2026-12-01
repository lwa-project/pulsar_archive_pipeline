#!/usr/bin/env python3

"""
Exit with a non-zero status if an rfifind mask zaps more than 40% of the
channels or intervals.  The single-pulse search uses this to decide whether
to apply the mask.
"""

import sys

from presto import rfifind

a = rfifind.rfifind(sys.argv[1])

frac_chans = len(a.mask_zap_chans) / float(a.nchan)
frac_ints = len(a.mask_zap_ints) / float(a.nint)

print("%0.3f %0.3f" % (frac_chans, frac_ints))
if frac_chans > 0.4 or frac_ints > 0.4:
    sys.exit(1)

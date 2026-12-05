#!/usr/bin/env python3

"""
Ask dspsr how much RAM a given command line needs, on the CPU and on a GPU.

Runs dspsr once, on the CPU, with the same arguments but a 1 MB RAM limit.
dspsr then stops during setup (a few seconds) with

    insufficient RAM: limit=0 MB -> block=0 samples
    require=N samples -> a minimum of "-U X" on command line

X is the CPU minimum in MB.  The GPU minimum is predicted from the same run:
LWA data are unpacked on the CPU and then copied to the GPU, and that copy
is one more buffer in dspsr's accounting (copies=3 instead of 2).  A buffer
costs 4 bytes x ndim x npol x nchan per sample, read from dspsr's -V output
(16 bytes for DRX), so

    GPU minimum = X + N * bytes_per_buffer_sample / 2**20

This matched direct -cuda probes exactly for -F512..4096, DM 5..100 and
35-79 MHz with dspsr 411c16da.  It assumes the source can't unpack straight
into GPU memory, which is the case for DRX.

Prints "<cpu_MB> <gpu_MB>" (each rounded up and multiplied by --scale), or
one of them with --cpu / --gpu, for use as -minram=<value>.  Any -minram,
-U, -O, -cuda and -t options given are dropped from the probe, so nothing is
written and no GPU is used.  Exits non-zero, printing nothing on stdout, if
dspsr does not report a minimum.

With --plan it applies the pipeline's memory rule instead and prints
"<device> <gpu_MB> <cpu_MB>":

    minram = max(minimum, min(2 x minimum, cap))     (cap: --cap, 16384 MB)
    device = gpu if the GPU minimum (x1) fits under the cap, else cpu

Twice the minimum lets dspsr use larger blocks (fewer overlap samples to
recompute); the cap keeps a job well inside a 20 GB GPU and leaves RAM for
the other jobs on a node.  <gpu_MB> is "-" when the GPU minimum is over the
cap.  <cpu_MB> is always given, as the fallback if no GPU is free.

Usage:
    dspsr_minram.py [--cpu|--gpu|--plan] [--scale S] [--cap MB] [--timeout T] -- <dspsr arguments>
Example:
    read cpu gpu < <(dspsr_minram.py -- -F1024:D -b2048 -E psr.par psr.hdr)
    dspsr -minram=$gpu -cuda 1 ... || dspsr -minram=$cpu -t1 ...
"""

import os
import re
import sys
import math
import argparse
import tempfile
import subprocess

_MIN_RE = re.compile(r'require=(\d+) samples -> a minimum of "-U\s*([0-9.eE+]+)"')
_ACC_RE = re.compile(r'set_block_size copies=(\d+) nbit=\d+ nbyte=([0-9.eE+]+) total=([0-9.eE+]+)')

# options dropped from the probe, and whether they take a separate value
_DROP_WITH_VALUE = ('-U', '-O', '-minram', '-cuda', '-t')


def strip_options(args):
    """Remove -minram/-U/-O/-cuda/-t options ('-Xvalue', '-X=value' or '-X value')."""
    out = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in _DROP_WITH_VALUE:
            skip = True
            continue
        if a.startswith('-minram') or a.startswith('-cuda') \
           or re.match(r'^-[UOt]\S', a):
            continue
        out.append(a)
    return out


def probe(dspsr_args, dspsr='dspsr', timeout=120):
    """
    Return (cpu_MB, gpu_MB) as floats, from one CPU-only dspsr run.
    Raise RuntimeError if dspsr doesn't report a minimum.
    """
    args = strip_options(dspsr_args)
    with tempfile.TemporaryDirectory(prefix='dspsr_minram_') as tmp:
        cmd = [dspsr, '-V', '-minram=1', '-O', os.path.join(tmp, 'probe')] + args
        try:
            p = subprocess.run(cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"dspsr did not stop within {timeout} s")
    text = p.stdout.decode(errors='replace')
    m = _MIN_RE.search(text)
    a = _ACC_RE.search(text)
    if m is None or a is None:
        tail = '\n'.join(l for l in text.strip().splitlines()[-10:])
        raise RuntimeError(f"no minimum in dspsr output (rc={p.returncode}):\n{tail}")
    nsamp = int(m.group(1))
    cpu_mb = float(m.group(2))
    copies, nbyte, total = int(a.group(1)), float(a.group(2)), float(a.group(3))
    # total = nbyte * ndim*npol*nchan, nbyte = nbit/8 + copies*4
    bytes_per_buffer = 4.0 * total / nbyte
    gpu_mb = cpu_mb + nsamp * bytes_per_buffer / 2**20
    return cpu_mb, gpu_mb


def rule(minimum, cap):
    """The pipeline memory rule: max(minimum, min(2 x minimum, cap)), in whole MB."""
    return int(math.ceil(max(minimum, min(2 * minimum, cap))))


def plan(cpu_mb, gpu_mb, cap=16384):
    """
    Return (device, gpu_minram, cpu_minram) for the pipeline.  device is
    'gpu' if the GPU minimum fits under the cap, otherwise 'cpu' and
    gpu_minram is '-'.
    """
    if gpu_mb <= cap:
        return 'gpu', rule(gpu_mb, cap), rule(cpu_mb, cap)
    return 'cpu', '-', rule(cpu_mb, cap)


def main(argv):
    if '--' in argv:
        i = argv.index('--')
        own, dspsr_args = argv[:i], argv[i+1:]
    else:
        own, dspsr_args = [], argv
    parser = argparse.ArgumentParser(
        description="Print the -minram (MB) dspsr needs on the CPU and on a GPU",
        epilog="Put the dspsr arguments after '--'.")
    which = parser.add_mutually_exclusive_group()
    which.add_argument('--cpu', action='store_true', help='print only the CPU value')
    which.add_argument('--gpu', action='store_true', help='print only the GPU value')
    which.add_argument('--plan', action='store_true',
                       help='print "<device> <gpu_MB> <cpu_MB>" from the pipeline memory rule')
    parser.add_argument('--cap', type=float, default=16384,
                        help='upper limit in MB for --plan (default 16384)')
    parser.add_argument('--scale', type=float, default=1.0,
                        help='multiply the minimum by this (default 1)')
    parser.add_argument('--timeout', type=float, default=120,
                        help='seconds to wait for dspsr (default 120)')
    parser.add_argument('--dspsr', default='dspsr',
                        help='dspsr executable (default: dspsr on PATH)')
    opts = parser.parse_args(own)
    if not dspsr_args:
        parser.error("no dspsr arguments given")

    try:
        cpu_mb, gpu_mb = probe(dspsr_args, dspsr=opts.dspsr, timeout=opts.timeout)
    except RuntimeError as e:
        print(f"dspsr_minram: {e}", file=sys.stderr)
        return 1
    if opts.plan:
        print(*plan(cpu_mb, gpu_mb, opts.cap))
        return 0
    cpu = int(math.ceil(cpu_mb * opts.scale))
    gpu = int(math.ceil(gpu_mb * opts.scale))
    if opts.cpu:
        print(cpu)
    elif opts.gpu:
        print(gpu)
    else:
        print(cpu, gpu)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

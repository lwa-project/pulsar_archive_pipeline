#!/usr/bin/env python3

"""
Write a station_metadata.txt that points at the station metadata bundles
(the LK018_NNNN.tgz files) that go with an observation.  Each bundle holds a
<session>_metadata.txt that names the raw DRX file it belongs to, so the
match is exact rather than by date.

Usage:
  create_station_metadata.py RAWFILE [RAWFILE ...]
      Match bundles in each raw file's directory against the raw file names
      and write the result to stdout.  This is what the Makefile runs.

  create_station_metadata.py --backfill RAWROOT OUTDIR [PSR ...]
      For each pulsar directory under RAWROOT (or only the ones given), group
      its bundles by the MJD of the raw file they name and write
      OUTDIR/<PSR>/<MJD>/station_metadata.txt for each MJD.
"""

import argparse
import glob
import os
import re
import sys
import tarfile

TAG_RE = re.compile(r'\[(\d{6}_\d{9})\]')


def bundle_tags(bundle):
    """Return the raw file names listed in a bundle's _metadata.txt."""
    tags = []
    try:
        with tarfile.open(bundle, 'r:gz') as tf:
            for member in tf:
                if member.isfile() and member.name.endswith('_metadata.txt'):
                    fh = tf.extractfile(member)
                    text = fh.read().decode('ascii', errors='replace')
                    tags.extend(TAG_RE.findall(text))
                    break
    except (tarfile.TarError, OSError, EOFError) as e:
        sys.stderr.write("Warning: cannot read %s: %s\n" % (bundle, str(e)))
    return tags


def scan_directory(dirname):
    """Return {raw file name: [bundle names]} for the bundles in a directory."""
    found = {}
    for bundle in sorted(glob.glob(os.path.join(dirname, '*.tgz'))):
        for tag in bundle_tags(bundle):
            found.setdefault(tag, []).append(os.path.basename(bundle))
    return found


def project_session(bundle):
    """Split a bundle name like LK018_1455.tgz into ('LK018', '1455')."""
    stem = bundle[:-4] if bundle.endswith('.tgz') else bundle
    if '_' not in stem:
        return stem, 'unknown'
    project, session = stem.rsplit('_', 1)
    return project, session


def format_file(rows):
    """rows is a list of (raw file name, bundle name or None)."""
    lines = ["# Station metadata for this observation",
             "# The station's metadata bundle for each raw file is <project>_<session>.tgz",
             "# raw_file          project  session"]
    for raw, bundle in rows:
        if bundle:
            project, session = project_session(bundle)
        else:
            project, session = "not_found", "not_found"
        lines.append("%-19s %-8s %s" % (raw, project, session))
    return "\n".join(lines) + "\n"


def from_raw_files(rawfiles):
    rows = []
    cache = {}
    for rawfile in rawfiles:
        dirname = os.path.dirname(os.path.abspath(rawfile))
        if dirname not in cache:
            cache[dirname] = scan_directory(dirname)
        tag = os.path.basename(rawfile)
        bundles = cache[dirname].get(tag, [])
        if not bundles:
            sys.stderr.write("Warning: no metadata bundle found for %s\n" % tag)
            rows.append((tag, None))
        for bundle in bundles:
            rows.append((tag, bundle))
    return format_file(rows)


def backfill(rawroot, outdir, pulsars):
    if not pulsars:
        pulsars = sorted(os.path.basename(d) for d in glob.glob(os.path.join(rawroot, '[BJ]*'))
                         if os.path.isdir(d))
    nfile = 0
    for psr in pulsars:
        found = scan_directory(os.path.join(rawroot, psr))
        bymjd = {}
        for tag, bundles in found.items():
            # Raw file names start with the MJD zero-padded to 6 digits
            mjd = str(int(tag.split('_')[0]))
            for bundle in bundles:
                bymjd.setdefault(mjd, []).append((tag, bundle))
        for mjd, rows in sorted(bymjd.items()):
            mjddir = os.path.join(outdir, psr, mjd)
            if not os.path.isdir(mjddir):
                os.makedirs(mjddir)
            with open(os.path.join(mjddir, 'station_metadata.txt'), 'w') as fh:
                fh.write(format_file(sorted(rows)))
            nfile += 1
        print("%s: %d MJDs" % (psr, len(bymjd)))
    print("Wrote %d station_metadata.txt files under %s" % (nfile, outdir))


def main(args):
    parser = argparse.ArgumentParser(description="point at the station metadata bundles for an observation")
    parser.add_argument('--backfill', nargs=2, metavar=('RAWROOT', 'OUTDIR'),
                        help="write files for every MJD with bundles under RAWROOT")
    parser.add_argument('names', nargs='*',
                        help="raw files, or with --backfill, the pulsars to do (default all)")
    args = parser.parse_args(args)

    if args.backfill:
        backfill(args.backfill[0], args.backfill[1], args.names)
    else:
        if not args.names:
            parser.error("no raw files given")
        sys.stdout.write(from_raw_files(args.names))


if __name__ == "__main__":
    main(sys.argv[1:])

#!/usr/bin/env python3

"""
Look for new pulsar observations in DATA_PATH and add them to the job
database.  Observations with unusable raw data are recorded as 'failed-obs'
so they can be reported back to pulsar_monitoring.
"""

import os
import sys
import glob
import time
import sqlite3
import tarfile
import argparse

from common import *


def load_skip_list():
    try:
        with open(SKIP_FILE, 'r') as fh:
            return set(line.strip() for line in fh if line.strip())
    except OSError:
        return set()


def load_known_pulsars():
    conn = sqlite3.connect(PULSARS_DATABASE)
    names = set(row[0] for row in conn.execute("SELECT name FROM LWAPulsars"))
    conn.close()
    return names


def find_raw_files(pulsardir):
    """
    Return the raw DRX files in a pulsar directory as a sorted list of
    (filename, mjd, identifier) tuples.
    """

    raw = []
    for filename in glob.glob(os.path.join(pulsardir, '06*')):
        basename = os.path.basename(filename)
        if '-' in basename or 'timetags' in basename:
            continue
        parts = basename.split('_')
        if len(parts) != 2:
            continue
        try:
            mjd = int(parts[0], 10)
            int(parts[1], 10)
        except ValueError:
            continue
        raw.append((filename, mjd, parts[1]))
    raw.sort()
    return raw


def group_observations(raw):
    """
    Group raw files into observations.  The two beams of an observation are
    recorded to files with consecutive identifiers.
    """

    filenames = set(r[0] for r in raw)
    used = set()
    observations = []
    for filename, mjd, identifier in raw:
        if filename in used:
            continue
        partner = os.path.join(os.path.dirname(filename),
                               "%s_%s" % (os.path.basename(filename).split('_')[0],
                                          str(int(identifier, 10)+1).zfill(len(identifier))))
        if partner in filenames and partner not in used:
            observations.append((mjd, [filename, partner]))
            used.update([filename, partner])
        else:
            observations.append((mjd, [filename]))
            used.add(filename)
    return observations


def classify(files):
    """
    Decide how to reduce an observation.  Returns (status, mode, file1,
    file2, reason).
    """

    if len(files) == 1:
        size = os.path.getsize(files[0])
        if size == 0:
            return 'failed-obs', 'single', files[0], None, "the only beam file is empty"
        return 'queued', 'single', files[0], None, "only one beam file was recorded"

    size1, size2 = (os.path.getsize(f) for f in files)
    if size1 == 0 and size2 == 0:
        return 'failed-obs', 'combined', files[0], files[1], "both beam files are empty"
    if size1 == 0 or size2 == 0:
        good, empty = (files[1], files[0]) if size1 == 0 else (files[0], files[1])
        return 'queued', 'single', good, empty, \
               "%s is empty; reducing the other beam only" % os.path.basename(empty)

    diff = abs(1.0 - size1/float(size2))
    if diff > MAX_SIZE_DIFF:
        return 'failed-obs', 'combined', files[0], files[1], \
               "beam files differ in size by %.2f%%" % (diff*100)
    return 'queued', 'combined', files[0], files[1], None


# DRX sample rate (Hz) for each SDF OBS_BW filter code
DRX_SAMPLE_RATES = {1: 250e3, 2: 500e3, 3: 1e6, 4: 2e6, 5: 4.9e6, 6: 9.8e6, 7: 19.6e6}

# A DRX beam file holds 4 streams (2 tunings x 2 polarizations) of 4128-byte
# frames, each carrying 4096 samples.
DRX_BYTES_PER_SAMPLE = 4 * 4128 / 4096.0


def expected_sizes(pulsardir):
    """
    Return {raw file name: expected size in bytes} for the raw files in a
    pulsar directory, from the session metadata tarballs (LK018_*.tgz) that
    are copied with them: the SDF gives each observation's duration and
    bandwidth (and whether the beam is HIGH_DR), and the metadata file names
    the raw file it produced.
    """

    sizes = {}
    for tgz in glob.glob(os.path.join(pulsardir, '*.tgz')):
        try:
            with tarfile.open(tgz, 'r:gz') as tf:
                name = os.path.basename(tgz)[:-4]
                sdf = tf.extractfile(name + '.txt').read().decode('ascii', 'replace')
                meta = tf.extractfile(name + '_metadata.txt').read().decode('ascii', 'replace')
        except (OSError, KeyError, tarfile.TarError, AttributeError):
            continue

        # Collect each observation's duration, bandwidth, and beam type.  A
        # HIGH_DR beam ('HIGH_DR' or '2') records 8-bit samples instead of 4-bit,
        # which doubles the data volume.
        observations = []
        for line in sdf.split('\n'):
            fields = line.split(None, 1)
            if len(fields) != 2:
                continue
            key, value = fields[0], fields[1].strip()
            if key == 'OBS_ID':
                observations.append({'dur': 0.0, 'bw': None, 'high_dr': False})
            elif not observations:
                continue
            elif key == 'OBS_DUR':
                observations[-1]['dur'] = int(value) / 1000.0
            elif key == 'OBS_BW':
                observations[-1]['bw'] = int(value)
            elif key == 'OBS_B':
                observations[-1]['high_dr'] = value in ('HIGH_DR', '2')
        total = sum(o['dur'] * DRX_SAMPLE_RATES.get(o['bw'], 0) * DRX_BYTES_PER_SAMPLE * (2 if o['high_dr'] else 1)
                    for o in observations)
        if not total:
            continue
        for line in meta.split('\n'):
            if '[' in line and ']' in line:
                sizes[line.split('[', 1)[1].split(']', 1)[0]] = total
    return sizes


def find_job(conn, files):
    """
    Return the job (id, status) that uses any of these raw files, or None.
    """

    marks = ','.join('?'*len(files))
    return conn.execute("SELECT id, status FROM jobs WHERE file1 IN (%s) OR file2 IN (%s)" % (marks, marks),
                        files+files).fetchone()


def scan(conn, skip=None, pending=None, now=None):
    """
    Look at every observation in DATA_PATH and decide what discover.py would
    do with it.  Yields (psr, mjd, files, state, job) where state is one of

      'skip'     - the pulsar is in the skip list (files is empty)
      'known'    - already in the job database as `job` (id, status)
      'deleting' - its raw data is queued for deletion
      'arriving' - a file isn't readable yet or changed in the last
                   MIN_FILE_AGE, so it is probably still being copied
      'ready'    - ready to be added to the job database

    report.py uses this to list the observations that are still arriving.
    """

    skip = load_skip_list() if skip is None else skip
    pending = get_pending_deletions() if pending is None else pending
    now = time.time() if now is None else now

    for pulsardir in sorted(glob.glob(os.path.join(DATA_PATH, '[BJ]*'))):
        psr = os.path.basename(pulsardir)
        if psr in skip:
            yield psr, None, [], 'skip', None
            continue

        for mjd, files in group_observations(find_raw_files(pulsardir)):
            job = find_job(conn, files)
            if job is not None:
                state = 'known'
            elif any(f in pending for f in files):
                state = 'deleting'
            elif any(not os.access(f, os.R_OK) or now - os.path.getmtime(f) < MIN_FILE_AGE for f in files):
                state = 'arriving'
            else:
                state = 'ready'
            yield psr, mjd, files, state, job


def main(args):
    exit_if_running(__file__)
    if not os.path.exists(DATABASE):
        print("Cannot find %s, run init_database.py first" % DATABASE)
        sys.exit(1)

    known = load_known_pulsars()
    now = time.time()

    conn = connect()
    for psr, mjd, files, state, job in scan(conn, now=now):
        if state == 'skip':
            if args.verbose:
                print("%s: in the skip list, skipping" % psr)
            continue

        label = "%s, MJD %i (%s)" % (psr, mjd, ', '.join(os.path.basename(f) for f in files))
        if state == 'known':
            if args.verbose:
                print("%s: already job %i (%s)" % (label, job['id'], job['status']))
            continue
        if state == 'deleting':
            print("%s: queued for deletion, skipping" % label)
            continue
        if state == 'arriving':
            print("%s: still being written, skipping for now" % label)
            continue

        status, mode, file1, file2, reason = classify(files)
        if status == 'queued':
            if psr not in known:
                status, reason = 'hold', "%s is not in LWAPulsarsList.db" % psr
            elif not os.path.exists(os.path.join(TZPAR_PATH, psr+'.par')):
                status, reason = 'hold', "tzpar/%s.par is missing" % psr
            elif not os.path.exists(os.path.join(TZPAR_PATH, 'hdr', psr+'.hdr')):
                status, reason = 'hold', "tzpar/hdr/%s.hdr is missing" % psr

        # Check again under the lock, in case another copy of discover.py
        # (e.g. one run by hand) added the observation in the meantime.
        # file1 is also UNIQUE in the database.
        with job_lock():
            if find_job(conn, files) is not None:
                continue
            conn.execute("""INSERT INTO jobs (psr, mjd, file1, file2, mode, status, reason, created, updated)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                         (psr, mjd, file1, file2, mode, status, reason, now, now))
            conn.commit()
        print("%s: added as %s %s%s" % (label, mode, status, '' if reason is None else ' (%s)' % reason))
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Find new pulsar observations and add them to the job database",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='also report observations that are skipped or already known')
    args = parser.parse_args()
    main(args)

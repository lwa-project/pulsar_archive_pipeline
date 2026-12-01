#!/usr/bin/env python3

"""
Run on each processing node from cron.  Checks the outputs of reductions
that finished on this node, removes the large intermediate files, and copies
the results to the LWA Pulsar Archive.
"""

import os
import sys
import glob
import time
import shutil
import subprocess
import argparse
from socket import gethostname

from common import *
import review


# Expected number of outputs: (allowed .ar counts, _subs_ FITS count, .pfd count)
EXPECTED = {'single':   ((2, 4), 2, 8),
            'combined': ((4, 8), 5, 20)}


def set_status(conn, job, status, reason=None):
    conn.execute("UPDATE jobs SET status=?, reason=?, updated=? WHERE id=?",
                 (status, reason, time.time(), job['id']))
    conn.commit()
    print("Job %i (%s, MJD %i): %s%s" % (job['id'], job['psr'], job['mjd'], status,
                                        '' if reason is None else ' - %s' % reason))


def validate(job, jobdir):
    """
    Check that the reduction produced the expected outputs.  Returns None if
    everything is there, otherwise a description of the problem.
    """

    n_ar, n_subs, n_pfd = EXPECTED[job['mode']]
    arfiles = glob.glob(os.path.join(jobdir, '*.ar'))
    subfiles = glob.glob(os.path.join(jobdir, '*_subs_*.fits'))
    pfdfiles = glob.glob(os.path.join(jobdir, '*.pfd'))
    problems = []
    if len(arfiles) not in n_ar:
        problems.append("%i .ar files (expected %s)" % (len(arfiles), ' or '.join(str(n) for n in n_ar)))
    if len(subfiles) != n_subs:
        problems.append("%i _subs_ files (expected %i)" % (len(subfiles), n_subs))
    if len(pfdfiles) != n_pfd:
        problems.append("%i .pfd files (expected %i)" % (len(pfdfiles), n_pfd))
    if problems:
        return "found " + ", ".join(problems)
    return None


def remove_intermediates(jobdir):
    """
    Remove the large search-mode FITS files, keeping the subbanded ones.
    """

    for filename in glob.glob(os.path.join(jobdir, '*.fits')):
        if '_subs_' in filename:
            continue
        try:
            os.remove(filename)
        except OSError:
            pass


def main(args):
    exit_if_running(__file__)
    hostname = gethostname()
    if hostname not in NODES:
        print("%s is not a configured processing node (see NODES in common.py)" % hostname)
        sys.exit(1)

    conn = connect()
    for job in conn.execute("SELECT * FROM jobs WHERE status='reduced' AND node=? ORDER BY mjd, id", (hostname,)).fetchall():
        jobdir = job_dir(job)

        problem = validate(job, jobdir)
        if problem is not None:
            set_status(conn, job, 'failed-v', problem)
            continue

        remove_intermediates(jobdir)
        size = get_dir_size(jobdir)
        conn.execute("UPDATE jobs SET size=? WHERE id=?", (size, job['id']))
        conn.commit()
        if size > MAX_JOB_SIZE:
            set_status(conn, job, 'failed-v', "job directory is %s after cleanup, larger than expected" % format_size(size))
            continue

        # Build the review page while the products are still here.  A problem
        # with the review should not hold up archiving.
        try:
            summary = review.write_review(job, jobdir)
            if summary['flags']:
                print("Job %i: review flags: %s" % (job['id'], '; '.join(summary['flags'])))
        except Exception as e:
            print("Job %i: could not build the review page: %s" % (job['id'], e))
            
        pulsardir = os.path.dirname(jobdir)
        cmd = ['rsync', '-rP', '--bwlimit=50000',
               '--exclude=make.pid', '--exclude=make.status', '--exclude=archive.log', '--exclude=archive.err',
               os.path.basename(jobdir),
               "%s:%s/%s/" % (ARCHIVE_HOST, ARCHIVE_PATH, job['psr'])]
        with open(os.path.join(jobdir, 'archive.log'), 'w') as fh:
            with open(os.path.join(jobdir, 'archive.err'), 'w') as eh:
                status = subprocess.call(cmd, cwd=pulsardir, stdout=fh, stderr=eh)
        if status != 0:
            set_status(conn, job, 'failed-a', "rsync exited with status %i; see archive.err" % status)
            continue

        # The products are in the archive; the local copy is no longer needed.
        # The raw data stay until someone runs clean.py.
        shutil.rmtree(jobdir, ignore_errors=True)
        try:
            os.rmdir(pulsardir)
        except OSError:
            pass
        set_status(conn, job, 'completed')
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Check finished pulsar reductions and copy them to the archive",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    args = parser.parse_args()
    main(args)

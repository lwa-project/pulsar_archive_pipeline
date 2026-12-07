#!/usr/bin/env python3

"""
Manually change the status of pipeline jobs, e.g. to requeue a job after
fixing the problem that made it fail.
"""

import os
import sys
import time
import argparse

from common import *


# Statuses that can be set by hand
_ALLOWED = ['queued', 'hold', 'failed-obs', 'reduced', 'completed']


def main(args):
    conn = connect()
    for job_id in args.job:
        job = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if job is None:
            print("Job %i does not exist" % job_id)
            continue

        print("Job %i: %s, MJD %i (%s) is '%s'%s" % (job['id'], job['psr'], job['mjd'], job['mode'], job['status'],
                                                   '' if job['reason'] is None else ' - %s' % job['reason']))
        if job['status'] == 'reducing':
            print("  it is still being reduced on %s; stop make there first" % job['node'])
            continue
        if args.status == 'queued' and job['workdir'] is not None and os.path.exists(job_dir(job)):
            print("  note: %s still exists on %s and must be removed before it can be reduced again" \
                  % (job_dir(job), job['node']))

        if not args.yes:
            yes_no = input("  change it to '%s'? [y/N] " % args.status)
            if yes_no.lower() not in ('y', 'yes'):
                print("  skipping")
                continue

        if args.status == 'queued':
            # Start over: forget where it ran before and how often make was run
            conn.execute("UPDATE jobs SET status=?, reason=?, node=NULL, workdir=NULL, size=NULL, attempts=0, updated=? WHERE id=?",
                         (args.status, args.reason, time.time(), job['id']))
        else:
            # 'reduced' keeps the node so archive.py retries on the node that did the reduction
            conn.execute("UPDATE jobs SET status=?, reason=?, updated=? WHERE id=?",
                         (args.status, args.reason, time.time(), job['id']))
        conn.commit()
        print("  updated")
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Manually change the status of pulsar pipeline jobs",
        epilog="Use 'queued' to reduce a job again, 'reduced' to retry archiving it, and 'hold' to set it aside.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('status', type=str, choices=_ALLOWED,
                        help='new status')
    parser.add_argument('job', type=int, nargs='+',
                        help='job ID(s) to update, as shown by report.py')
    parser.add_argument('-r', '--reason', type=str,
                        help='note explaining the change')
    parser.add_argument('-y', '--yes', action='store_true',
                        help='do not ask for confirmation')
    args = parser.parse_args()
    main(args)

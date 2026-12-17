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
import review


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

        # The change is only made if the job still has the status shown above.
        # A cron script may have moved it on while the question was waiting
        # for an answer.
        if args.status == 'queued':
            # Start over: forget where it ran before, how often make was run,
            # and any acknowledgement of the old reduction
            changed = set_status(conn, job, args.status, args.reason, quiet=True,
                                 node=None, workdir=None, size=None, attempts=0,
                                 acked=None, acked_by=None, ack_note=None)
            if changed:
                review.mark_requeued(job)
        else:
            # 'reduced' keeps the node so archive.py retries on the node that did the reduction
            changed = set_status(conn, job, args.status, args.reason, quiet=True)
        if changed:
            print("  updated")
        else:
            now = conn.execute("SELECT status FROM jobs WHERE id=?", (job['id'],)).fetchone()
            print("  not updated: the job changed to '%s' in the meantime; check it and try again" % now['status'])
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

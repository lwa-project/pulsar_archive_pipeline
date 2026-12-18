#!/usr/bin/env python3

"""
Review the state of the pipeline and queue the raw data of archived
observations for deletion.

Only observations that are in the archive and whose reduction someone has
acknowledged (review.py ack) are deleted.  Run from cron with --auto, it
queues the raw data of every such observation that has been in the archive
for at least RAW_RETENTION.  Run by hand, it lists what needs attention and
what can be deleted, and deletes it with --yes.  Raw data of failed or held
jobs is never deleted automatically.
"""

import os
import sys
import time
import subprocess
import argparse

from common import *
import review


RMRD = "/usr/local/bin/rmrd"

# Report reductions that have been running longer than this (seconds)
LONG_REDUCTION = 2 * 86400


def age(timestamp):
    days = (time.time() - timestamp) / 86400
    if days < 1:
        return "%.0f hr" % (days*24)
    return "%.1f days" % days


def raw_files(job):
    return [f for f in (job['file1'], job['file2']) if f is not None]


def raw_size(job):
    total = 0
    for f in raw_files(job):
        try:
            total += os.path.getsize(f)
        except OSError:
            pass
    return total


def find_archived(jobs):
    """
    Return the IDs of the jobs whose products are present in the archive.
    """

    if not jobs:
        return set()
    paths = ["%s/%i" % (job['psr'], job['mjd']) for job in jobs]
    cmd = ['ssh', ARCHIVE_HOST, "cd %s && ls -d %s" % (ARCHIVE_PATH, ' '.join(paths))]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    found = set(proc.stdout.split())
    return set(job['id'] for job, path in zip(jobs, paths) if path in found)


def show_attention(conn):
    """
    Print the jobs that need someone's attention.
    """

    print("== Needs attention")
    rows = conn.execute("SELECT * FROM jobs WHERE status IN (%s) ORDER BY updated" % ','.join('?'*len(ATTENTION_STATUSES)),
                        ATTENTION_STATUSES).fetchall()
    for job in rows:
        print("  %4i  %-12s MJD %i  %-10s for %-9s  %s" % (job['id'], job['psr'], job['mjd'], job['status'],
                                                         age(job['updated']), job['reason'] or ''))
    long_running = conn.execute("SELECT * FROM jobs WHERE status='reducing' AND updated<?",
                                (time.time()-LONG_REDUCTION,)).fetchall()
    for job in long_running:
        paused = " (paused for correlation)" if is_paused(job['node']) else ""
        print("  %4i  %-12s MJD %i  reducing on %s for %s%s" % (job['id'], job['psr'], job['mjd'], job['node'],
                                                              age(job['updated']), paused))
    if not rows and not long_running:
        print("  nothing")
    print("")

    print("== Pipeline")
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status ORDER BY status"):
        print("  %-10s %i" % (row['status'], row['n']))
    print("")


def main(args):
    if args.auto:
        if args.include_failed_obs:
            print("--include-failed-obs can't be used with --auto; delete failed-obs data by hand")
            sys.exit(2)
        exit_if_running(__file__)
        args.yes = True

    if not os.path.exists(DATABASE):
        print("Cannot find %s, run init_database.py first" % DATABASE)
        sys.exit(1)

    conn = connect()
    show_attention(conn)

    statuses = ['completed']
    if args.include_failed_obs:
        statuses.append('failed-obs')
    query = "SELECT * FROM jobs WHERE status IN (%s)" % ','.join('?'*len(statuses))
    params = list(statuses)
    if args.job:
        query += " AND id IN (%s)" % ','.join('?'*len(args.job))
        params.extend(args.job)
    if args.auto:
        # Keep a window in which a problem can still be fixed by reducing again
        query += " AND updated<?"
        params.append(time.time() - RAW_RETENTION)
    jobs = conn.execute(query + " ORDER BY mjd, id", params).fetchall()

    archived = find_archived([job for job in jobs if job['status'] == 'completed'])

    print("== Raw data that can be deleted")
    print("  Review pages: %s/index.html" % REVIEW_PATH)
    ready = []
    for job in jobs:
        note = ''
        if job['status'] == 'completed' and job['id'] not in archived:
            note = "  ** NOT FOUND in the archive, will not delete **"
        elif job['status'] == 'completed' and job['acked'] is None:
            note = "  ** not acknowledged yet (review.py ack %i), will not delete **" % job['id']
        elif job['status'] == 'failed-obs':
            note = "  (failed-obs: %s)" % job['reason']
        elif job['status'] == 'completed':
            note = "  acknowledged%s" % ('' if not job['ack_note'] else ': %s' % job['ack_note'])
        if not note.startswith('  **'):
            ready.append(job)
        print("  %4i  %-12s MJD %i  %10s%s" % (job['id'], job['psr'], job['mjd'], format_size(raw_size(job)), note))
    if not jobs:
        print("  nothing")
    print("  total: %s in %i observation(s)" % (format_size(sum(raw_size(j) for j in ready)), len(ready)))
    print("")

    if not args.yes:
        if ready:
            print("Nothing deleted.  Re-run with --yes to queue these for deletion.")
        conn.close()
        return

    for job in ready:
        # Hold the job lock from the check to the status change, so that the
        # job can't be requeued by hand while its raw data is being queued for
        # deletion.  rmrd only adds the files to a queue, so this is quick.
        with job_lock():
            current = conn.execute("SELECT status FROM jobs WHERE id=?", (job['id'],)).fetchone()
            if current is None or current['status'] != job['status']:
                print("Job %i: its status changed to %s, leaving it alone" \
                      % (job['id'], None if current is None else current['status']))
                continue
            ok = True
            for f in raw_files(job):
                if os.path.exists(f):
                    ok &= (subprocess.call([RMRD, '-f', f]) == 0)
            if ok:
                # A failed observation stays a failure as far as pulsar_monitoring is concerned
                new_status = 'discarded' if job['status'] == 'failed-obs' else 'cleaned'
                conn.execute("UPDATE jobs SET status=?, updated=? WHERE id=?", (new_status, time.time(), job['id']))
                conn.commit()
        if ok:
            review.remove_review(job)
            print("Job %i: raw data queued for deletion" % job['id'])
        else:
            print("Job %i: rmrd failed, leaving the job as it is" % job['id'])
    review.build_index()
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Review the pulsar pipeline and queue archived raw data for deletion",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-y', '--yes', action='store_true',
                        help='actually queue the raw data for deletion')
    parser.add_argument('-a', '--auto', action='store_true',
                        help='for cron: queue the raw data of observations archived more than RAW_RETENTION ago, without asking')
    parser.add_argument('-j', '--job', type=int, nargs='+',
                        help='only consider these job IDs')
    parser.add_argument('--include-failed-obs', action='store_true',
                        help='also delete the raw data of failed-obs observations')
    args = parser.parse_args()
    main(args)

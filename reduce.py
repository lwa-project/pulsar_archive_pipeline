#!/usr/bin/env python3

"""
Run on each processing node from cron.  Checks on the reduction running on
this node, records whether it finished or failed, and starts the next queued
observation when the node is free.
"""

import os
import re
import sys
import time
import shutil
import subprocess
import argparse
from socket import gethostname

from common import *


_MAKE_ERROR_RE = re.compile(r"make(?:\[\d+\])?: \*\*\* \[(?:[^\]]*?:\d+: )?(?P<target>[^\]]+)\] Error (?P<code>\d+)")


def describe_failure(jobdir, exit_code):
    """
    Find the make target that failed from reducepulsar.out.
    """

    target = None
    try:
        with open(os.path.join(jobdir, 'reducepulsar.out'), 'r', errors='replace') as fh:
            for line in fh:
                mtch = _MAKE_ERROR_RE.search(line)
                if mtch is not None:
                    target = mtch.group('target')
    except OSError:
        return "make exited with status %i and reducepulsar.out is missing" % exit_code

    if target is None:
        return "make exited with status %i" % exit_code
    return "make target %s failed" % target


def pid_is_running(jobdir):
    try:
        with open(os.path.join(jobdir, 'make.pid'), 'r') as fh:
            pid = int(fh.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def set_status(conn, job, status, reason=None):
    conn.execute("UPDATE jobs SET status=?, reason=?, updated=? WHERE id=?",
                 (status, reason, time.time(), job['id']))
    conn.commit()
    print("Job %i (%s, MJD %i): %s%s" % (job['id'], job['psr'], job['mjd'], status,
                                        '' if reason is None else ' - %s' % reason))


def check_running(conn, hostname):
    """
    Update the jobs that are reducing on this node.  Returns the number that
    are still running.
    """

    running = 0
    for job in conn.execute("SELECT * FROM jobs WHERE status='reducing' AND node=?", (hostname,)).fetchall():
        jobdir = job_dir(job)
        statusfile = os.path.join(jobdir, 'make.status')
        if os.path.exists(statusfile):
            with open(statusfile, 'r') as fh:
                exit_code = int(fh.read().strip() or -1)
            if exit_code == 0:
                set_status(conn, job, 'reduced')
            else:
                set_status(conn, job, 'failed-r', describe_failure(jobdir, exit_code))
        elif pid_is_running(jobdir):
            conn.execute("UPDATE jobs SET size=? WHERE id=?", (get_dir_size(jobdir), job['id']))
            conn.commit()
            running += 1
        else:
            set_status(conn, job, 'failed-r', "make stopped without recording a result (was the node restarted?)")
    return running


def space_needed(job):
    size1 = os.path.getsize(job['file1'])
    if job['mode'] == 'combined':
        return size1 + 2*os.path.getsize(job['file2'])
    return size1


def start_job(conn, job, hostname, config):
    """
    Claim a queued job, write its Makefile, and start make in the background.
    Returns True if the job was started.
    """

    workdir = config['workdir']
    cur = conn.execute("UPDATE jobs SET status='reducing', node=?, workdir=?, updated=? WHERE id=? AND status='queued'",
                       (hostname, workdir, time.time(), job['id']))
    conn.commit()
    if cur.rowcount == 0:
        # Another node got to it first
        return False
    job = conn.execute("SELECT * FROM jobs WHERE id=?", (job['id'],)).fetchone()

    jobdir = job_dir(job)
    if os.path.exists(jobdir):
        set_status(conn, job, 'failed-r', "%s already exists; check it, remove it, and requeue the job" % jobdir)
        return False
    os.makedirs(jobdir)

    makefile = "Make_%s.psr" % job['psr']
    cmd = [sys.executable, os.path.join(SCRIPT_PATH, 'makereducepulsar.py'), job['psr'],
           '1' if job['mode'] == 'combined' else '0', job['file1']]
    if job['mode'] == 'combined':
        cmd.append(job['file2'])
    with open(os.path.join(jobdir, makefile), 'w') as fh:
        with open(os.path.join(jobdir, 'makefile.err'), 'w') as eh:
            status = subprocess.call(cmd, cwd=jobdir, stdout=fh, stderr=eh, env=reduction_env())
    if status != 0:
        set_status(conn, job, 'failed-r', "Makefile generation failed; see makefile.err")
        return False

    if job['mode'] == 'single':
        open(os.path.join(jobdir, 'singlebeam'), 'w').close()

    # Run make detached from cron, recording its exit status when it finishes
    script = "( time make -j%i -l%i -f %s ) > reducepulsar.out 2>&1; echo $? > make.status" \
             % (config['make_jobs'], config['make_load'], makefile)
    proc = subprocess.Popen(['/bin/bash', '-c', script], cwd=jobdir, env=reduction_env(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    with open(os.path.join(jobdir, 'make.pid'), 'w') as fh:
        fh.write("%i\n" % proc.pid)
    print("Job %i (%s, MJD %i): started %s reduction in %s" % (job['id'], job['psr'], job['mjd'], job['mode'], jobdir))
    return True


def main(args):
    exit_if_running(__file__)
    hostname = gethostname()
    if hostname not in NODES:
        print("%s is not a configured processing node (see NODES in common.py)" % hostname)
        sys.exit(1)
    config = NODES[hostname]

    conn = connect()
    running = check_running(conn, hostname)
    if running > 0 or args.no_start:
        conn.close()
        return

    if is_correlator_active(hostname):
        print("This node is in use for eLWA correlation, not starting anything new")
        conn.close()
        return

    os.makedirs(config['workdir'], exist_ok=True)
    free = shutil.disk_usage(config['workdir']).free
    for job in conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY mjd, id").fetchall():
        if job['psr'] in LARGE_PULSARS and hostname not in LARGE_NODES:
            continue
        try:
            needed = space_needed(job)
        except OSError as e:
            # Could be a transient problem with the network mount, so skip
            # it for now rather than marking the observation as failed
            print("Job %i: cannot read the raw data (%s), skipping" % (job['id'], e))
            continue
        if needed > free:
            if args.verbose:
                print("Job %i needs %s but only %s is free, skipping" % (job['id'], format_size(needed), format_size(free)))
            continue
        if start_job(conn, job, hostname, config):
            break
    conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Check on and start pulsar reductions on this node",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-n', '--no-start', action='store_true',
                        help='only check on running reductions; do not start a new one')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='explain why queued jobs are skipped')
    args = parser.parse_args()
    main(args)

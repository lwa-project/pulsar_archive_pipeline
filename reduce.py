#!/usr/bin/env python3

"""
Run on each processing node from cron.  Checks on the reduction running on
this node, records whether it finished or failed, re-runs a failed make in
place up to MAX_RETRIES times, and starts the next queued observation when the
node is free.
"""

import os
import re
import sys
import time
import shutil
import sqlite3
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


def processes_in(jobdir):
    """
    Return the PIDs of any processes whose working directory is in jobdir.
    """

    import psutil

    jobdir = os.path.realpath(jobdir)
    pids = []
    for proc in psutil.process_iter(['pid', 'cwd']):
        cwd = proc.info['cwd']
        if cwd is not None and (cwd == jobdir or cwd.startswith(jobdir + os.sep)):
            pids.append(proc.pid)
    return pids


def check_running(conn, hostname, config, may_retry=True):
    """
    Update the jobs that are reducing on this node, re-running make for any
    that failed and have retries left.  Returns the number of jobs that still
    occupy the node: running, just restarted, or waiting for a retry, plus
    any job on hold here that still has processes running in its directory
    (one being finished by hand).
    """

    running = 0
    for job in conn.execute("SELECT * FROM jobs WHERE status='reducing' AND node=?", (hostname,)).fetchall():
        jobdir = job_dir(job)
        exit_code = make_exit_status(jobdir)
        if exit_code is not None:
            if exit_code == 0:
                set_status(conn, job, 'reduced')
                continue
            failure = describe_failure(jobdir, exit_code)
        elif make_is_running(jobdir):
            size = get_dir_size(jobdir)
            with job_lock():
                conn.execute("UPDATE jobs SET size=? WHERE id=?", (size, job['id']))
                conn.commit()
            running += 1
            continue
        else:
            failure = "make stopped without recording a result (was the node restarted?)"
            if processes_in(jobdir):
                # Re-running make now would run two copies side by side
                set_status(conn, job, 'failed-r', "%s, but processes are still running in %s" % (failure, jobdir))
                continue

        # Jobs started before the attempts column existed count as one run
        retries = max(job['attempts'], 1) - 1
        if retries >= MAX_RETRIES:
            if retries > 0:
                failure += " (after %i %s)" % (retries, 'retry' if retries == 1 else 'retries')
            set_status(conn, job, 'failed-r', failure)
            continue

        running += 1
        if not may_retry:
            reason = "waiting to retry: %s" % failure
            if job['reason'] != reason:
                set_status(conn, job, 'reducing', reason)
            continue
        retry_job(conn, job, config, failure)

    for job in conn.execute("SELECT * FROM jobs WHERE status='hold' AND node=? AND workdir IS NOT NULL", (hostname,)).fetchall():
        if processes_in(job_dir(job)):
            running += 1
    return running


def launch_make(jobdir, makefile, config):
    """
    Start make detached from cron.  Its PID goes in make.pid, and its exit
    status in make.status when it finishes.
    """

    script = "( time make -j%i -l%i -f %s ) > reducepulsar.out 2>&1; echo $? > make.status" \
             % (config['make_jobs'], config['make_load'], makefile)
    proc = subprocess.Popen(['/bin/bash', '-c', script], cwd=jobdir, env=reduction_env(),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    with open(os.path.join(jobdir, 'make.pid'), 'w') as fh:
        fh.write("%i\n" % proc.pid)


def retry_job(conn, job, config, failure):
    """
    Re-run make in the job directory.  The Makefile's targets that finished
    are reused, so only the steps that failed or never ran are redone.  The
    failed run's output is kept as reducepulsar.out.<n>.
    """

    jobdir = job_dir(job)
    makefile = "Make_%s.psr" % job['psr']
    if not os.path.exists(os.path.join(jobdir, makefile)):
        set_status(conn, job, 'failed-r', "%s; can't retry because %s is missing" % (failure, makefile))
        return

    # Record the retry before starting it.  If the job was changed in the
    # meantime (it can't be by hand while it's reducing, but check anyway),
    # leave it alone.
    attempt = max(job['attempts'], 1)
    if not set_status(conn, job, 'reducing',
                      "retry %i of %i after: %s (see reducepulsar.out.%i)" % (attempt, MAX_RETRIES, failure, attempt),
                      attempts=attempt + 1):
        return

    if os.path.exists(os.path.join(jobdir, 'reducepulsar.out')):
        os.replace(os.path.join(jobdir, 'reducepulsar.out'),
                   os.path.join(jobdir, 'reducepulsar.out.%i' % attempt))
    for name in ('make.status', 'make.pid'):
        try:
            os.unlink(os.path.join(jobdir, name))
        except FileNotFoundError:
            pass

    launch_make(jobdir, makefile, config)


def pulsar_dm(psr):
    """
    Return a pulsar's DM from the pulsar settings database, or None if the
    pulsar isn't in it.
    """

    conn = sqlite3.connect(PULSARS_DATABASE)
    try:
        row = conn.execute("SELECT dm FROM LWAPulsars WHERE name=?", (psr,)).fetchone()
    finally:
        conn.close()
    return None if row is None else float(row[0])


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

    # Claim the job.  This only succeeds if it's still queued, so if two
    # nodes try at once, only one of them gets it.
    workdir = config['workdir']
    if not set_status(conn, job, 'reducing', expect='queued', quiet=True, node=hostname, workdir=workdir):
        # Another node got to it first, or it was changed by hand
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

    launch_make(jobdir, makefile, config)
    with job_lock():
        conn.execute("UPDATE jobs SET attempts=1 WHERE id=?", (job['id'],))
        conn.commit()
    print("%s: started %s reduction in %s" % (job_label(job), job['mode'], jobdir))
    return True


def main(args):
    exit_if_running(__file__)
    hostname = gethostname()
    if hostname not in NODES:
        print("%s is not a configured processing node (see NODES in common.py)" % hostname)
        sys.exit(1)
    config = NODES[hostname]

    # Neither retries nor new jobs start while the node is correlating
    correlating = is_correlator_active(hostname)

    conn = connect()
    running = check_running(conn, hostname, config, may_retry=not (args.no_start or correlating))
    if running > 0 or args.no_start:
        conn.close()
        return

    if correlating:
        print("This node is in use for eLWA correlation, not starting anything new")
        conn.close()
        return

    os.makedirs(config['workdir'], exist_ok=True)
    free = shutil.disk_usage(config['workdir']).free
    for job in conn.execute("SELECT * FROM jobs WHERE status='queued' ORDER BY mjd, id").fetchall():
        if job['mode'] == 'combined' and hostname not in LARGE_NODES:
            dm = pulsar_dm(job['psr'])
            if dm is not None and dm > LARGE_DM:
                if args.verbose:
                    print("Job %i: DM %.1f needs one of %s, skipping" % (job['id'], dm, ', '.join(LARGE_NODES)))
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
                        help='only check on running reductions; do not start a new one or retry a failed one')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='explain why queued jobs are skipped')
    args = parser.parse_args()
    main(args)

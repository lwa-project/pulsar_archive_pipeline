"""
Common configuration and helpers for the LWA pulsar archive pipeline.
"""

import os
import glob
import time
import fcntl
import sqlite3
import contextlib
from socket import gethostname
from datetime import datetime, timezone

__version__ = "0.3"
__all__ = ['DATA_PATH', 'DATABASE_PATH', 'DATABASE', 'PULSARS_DATABASE', 'SKIP_FILE',
           'TZPAR_PATH', 'SCRIPT_PATH', 'RDQ_PATH', 'PAUSED_PIDS_PATH', 'CORRELATOR_FLAG_PATHS',
           'ARCHIVE_HOST', 'ARCHIVE_PATH', 'ARCHIVE_INDEX', 'WEB_PATH', 'REVIEW_PATH', 'NODES', 'LARGE_DM', 'LARGE_NODES',
           'COMBINED_PREPDATA_GB_PER_DM', 'COMBINED_PREPDATA_MEM_FRACTION',
           'MAX_SIZE_DIFF', 'MAX_JOB_SIZE', 'MIN_FILE_AGE', 'MAX_RETRIES', 'RAW_RETENTION',
           'FAILED_STATUSES', 'ATTENTION_STATUSES', 'REDUCING_STATUSES', 'FINISHED_STATUSES',
           'VERDICTS', 'JOB_LOCK',
           'connect', 'job_lock', 'set_status', 'job_label', 'find_script_pids', 'exit_if_running',
           'get_pending_deletions', 'is_correlator_active', 'is_paused',
           'get_dir_size', 'format_size', 'job_dir', 'reduction_env',
           'make_is_running', 'make_exit_status', 'write_atomic', 'iso_utc']


_BASE_PATH = os.path.dirname(os.path.abspath(__file__))

# Where the raw DRX observations from pulsar_monitoring (project LK018) arrive
DATA_PATH = "/data/network/recent_data/pulsar/LK018"

# Databases and lists that live with the code
DATABASE_PATH = os.path.join(_BASE_PATH, "database")
DATABASE = os.path.join(DATABASE_PATH, "pipeline.db")           # job tracking; not in git
PULSARS_DATABASE = os.path.join(DATABASE_PATH, "LWAPulsarsList.db")  # per-pulsar settings
SKIP_FILE = os.path.join(DATABASE_PATH, "PulsarProcessing.skip")

# Lock file guarding changes to the job database (see job_lock()); not in git
JOB_LOCK = os.path.join(DATABASE_PATH, "pipeline.lock")

TZPAR_PATH = os.path.join(_BASE_PATH, "tzpar")
SCRIPT_PATH = _BASE_PATH

# Pending deletions from the UCF recent data queue (rmrd)
RDQ_PATH = "/home/jdowell/ClusterManagement/recentDataQueue"

# Cluster sharing with eLWA correlation (see regulatejob.py in eLWA_job_manager)
PAUSED_PIDS_PATH = "/home/pulsar/%s_pausedpids"
CORRELATOR_FLAG_PATHS = ["/home/eLWA/%s", "/home/jdowell/%s"]

# Where reduced data products are archived
ARCHIVE_HOST = "lda10g.alliance.unm.edu"
ARCHIVE_PATH = "/FileStore/PulsarArchive"
# Datasette index of the archive, one row per prepfold fold (read only)
ARCHIVE_INDEX = "https://%s/explore/pulsar/pulsar_db" % ARCHIVE_HOST

# Where the status page (report.py --web) and the review pages are written.
# This is served by the web server on the head node as ~pulsar/.
WEB_PATH = "/home/pulsar/public_html"
REVIEW_PATH = os.path.join(WEB_PATH, "review")

# Processing nodes.  Each node reduces one observation at a time in its
# working directory.  lwaucf1-3 use /data/local/pulsar (confirmed 2026-12-02).
# lwaucf6 is not used: it's older, different hardware.
NODES = {'lwaucf1': {'workdir': '/data/local/pulsar', 'make_jobs': 8, 'make_load': 14},
         'lwaucf2': {'workdir': '/data/local/pulsar', 'make_jobs': 8, 'make_load': 14},
         'lwaucf3': {'workdir': '/data/local/pulsar', 'make_jobs': 8, 'make_load': 14},
        }

# Environment the reduction tools need.  On the nodes, PRESTO and friends are
# only set up for interactive login shells, so make run from cron (or a plain
# `ssh host command`) can't find readfile, rfifind, prepfold, ...  cron's default
# PATH also leaves out /usr/local/bin (dspsr, psrfits_subband, combine_lwa2, ...).
REDUCTION_ENV = {'PRESTO': '/usr/local/presto',
                 'TEMPO': '/usr/local/tempo',
                 'PGPLOT_DIR': '/usr/lib'}
REDUCTION_PATH = ['/usr/local/bin', '/usr/local/presto/bin', '/usr/local/cuda/bin']
REDUCTION_LD_LIBRARY_PATH = ['/usr/local/presto/lib']

# Combined-mode observations of pulsars with a DM above LARGE_DM are only
# reduced on LARGE_NODES.  The combined-band prepdata holds the whole
# dispersion sweep across 25-89 MHz in memory, about 3 GB per unit of DM
# whatever the channel count, so above DM ~58 it no longer fits in the 187 GB
# of lwaucf1 and lwaucf2.
LARGE_DM = 58
LARGE_NODES = ['lwaucf3']

# The combined-band prepdata needs about COMBINED_PREPDATA_GB_PER_DM GB of
# memory per unit of DM.  When that is more than COMBINED_PREPDATA_MEM_FRACTION
# of a node's memory, the Makefile holds it until the dspsr runs and the
# single-tuning prepdata runs are done, so they don't overlap.  Lower DMs are
# not held back.
COMBINED_PREPDATA_GB_PER_DM = 3.04
COMBINED_PREPDATA_MEM_FRACTION = 0.5

# Two beam files that differ in size by more than this fraction are flagged
# as a failed observation
MAX_SIZE_DIFF = 0.0024

# Refuse to archive a job directory larger than this (bytes)
MAX_JOB_SIZE = 110 * 1024**3

# Raw files must be at least this old (seconds) before they are considered
# complete
MIN_FILE_AGE = 30 * 60

# How many times reduce.py re-runs a failed make, in place, before marking the
# job failed-r.  A re-run reuses everything the earlier runs finished.
MAX_RETRIES = 3

# How long (seconds) `clean.py --auto` keeps the raw data of an archived
# observation before queuing it for deletion
RAW_RETENTION = 1 * 86400

# A job normally moves queued -> reducing -> reduced -> completed -> cleaned.
# Failure statuses, and what they mean:
FAILED_STATUSES = {'failed-obs': 'observation problem; the raw data is not usable',
                   'failed-r':   'reduction (make) failed',
                   'failed-v':   'output validation failed',
                   'failed-a':   'archiving (rsync) failed'}

# How the statuses are grouped in reports: jobs waiting for someone to look
# at them, jobs still on a node, and jobs that are done with.
ATTENTION_STATUSES = list(FAILED_STATUSES) + ['hold']
REDUCING_STATUSES = ['reducing', 'reduced']
FINISHED_STATUSES = ['completed', 'cleaned', 'discarded']

# What each status means for pulsar_monitoring
VERDICTS = {'queued':     'pending',
            'reducing':   'pending',
            'reduced':    'pending',
            'hold':       'pending',
            'completed':  'ok',
            'cleaned':    'ok',
            'discarded':  'requeue',    # failed-obs whose raw data was deleted
            'failed-obs': 'requeue',
            'failed-r':   'rereduce',
            'failed-v':   'rereduce',
            'failed-a':   'rereduce'}


def connect():
    """
    Open the job database.  It lives on the shared /home and is used from
    several nodes.  Changes to jobs are coordinated with job_lock(); the
    timeout only covers SQLite's own short internal locks.
    """

    conn = sqlite3.connect(DATABASE, timeout=60)
    conn.row_factory = sqlite3.Row
    with job_lock():
        _upgrade(conn)
    return conn


@contextlib.contextmanager
def job_lock(timeout=300):
    """
    Hold the pipeline's job lock for the duration of a with block.

    The cron scripts run on several nodes at once, and people run
    update_status.py by hand, all against one database.  Every change to a
    job, together with the check of the job's state that the change depends
    on, happens inside this lock.  That way two processes can't act on the
    same state: two nodes can't both claim a queued job, and a status set by
    hand can't be overwritten by a cron script that read the job earlier.

    The lock is a POSIX (fcntl) lock on JOB_LOCK.  That file is on the shared
    NFS /home, so the NFS lock manager on the file server enforces the lock
    across the nodes.  Hold it only briefly: never across make, rsync or
    anything else slow.  Raises TimeoutError if the lock isn't free within
    `timeout` seconds.

    The lock is not reentrant.  POSIX locks belong to the process, so taking
    it again inside a with block succeeds at once, and the inner release
    drops the outer lock too.  Inside a with block, don't call connect() or
    set_status(), which take the lock themselves; use conn.execute()
    directly.
    """

    with open(JOB_LOCK, 'a') as fh:
        deadline = time.time() + timeout
        while True:
            try:
                fcntl.lockf(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() > deadline:
                    raise TimeoutError("could not get the job lock (%s) within %i s" % (JOB_LOCK, timeout))
                time.sleep(0.5)
        try:
            yield
        finally:
            fcntl.lockf(fh, fcntl.LOCK_UN)


def set_status(conn, job, status, reason=None, expect=None, quiet=False, **columns):
    """
    Change a job's status and reason, plus any other columns given as
    keyword arguments, under the job lock.

    `expect` is the status, or list of statuses, the job must still have for
    the change to be made.  It defaults to the status in `job`, which is the
    state the caller based its decision on.  If the job has changed since
    then, for example because someone changed it by hand, nothing is written
    and False is returned.  Returns True if the change was made.  `quiet`
    suppresses the message saying what happened.
    """

    if expect is None:
        expect = [job['status']]
    elif isinstance(expect, str):
        expect = [expect]

    sets = ['status=?', 'reason=?', 'updated=?']
    params = [status, reason, time.time()]
    for name, value in columns.items():
        sets.append('%s=?' % name)
        params.append(value)
    params.append(job['id'])
    params.extend(expect)

    with job_lock():
        cur = conn.execute("UPDATE jobs SET %s WHERE id=? AND status IN (%s)" \
                           % (', '.join(sets), ','.join('?'*len(expect))), params)
        conn.commit()

    label = job_label(job)
    if cur.rowcount == 0:
        if not quiet:
            print("%s: not changed to %s, its status is no longer %s" % (label, status, ' or '.join(expect)))
        return False
    if not quiet:
        print("%s: %s%s" % (label, status, '' if reason is None else ' - %s' % reason))
    return True


def job_label(job):
    """
    Return how a job is named in messages: "Job 12 (B0329+54, MJD 60703)".
    """

    return "Job %i (%s, MJD %i)" % (job['id'], job['psr'], job['mjd'])


# Columns added to the jobs table since it was first created, with their
# definitions
_ADDED_COLUMNS = [('attempts', 'INTEGER NOT NULL DEFAULT 0'),
                  ('acked',    'REAL'),
                  ('acked_by', 'TEXT'),
                  ('ack_note', 'TEXT')]


def _upgrade(conn):
    """
    Add any columns that a database made by an older init_database.py lacks.
    """

    columns = [row['name'] for row in conn.execute("PRAGMA table_info(jobs)")]
    if not columns:
        # No jobs table yet (init_database.py hasn't been run)
        return
    for name, definition in _ADDED_COLUMNS:
        if name in columns:
            continue
        try:
            conn.execute("ALTER TABLE jobs ADD COLUMN %s %s" % (name, definition))
            conn.commit()
        except sqlite3.OperationalError as e:
            # Another node may have just added it
            if 'duplicate column' not in str(e):
                raise


def find_script_pids(filename):
    """
    Return the PIDs of other Python processes running the given script.
    """

    # Imported here so that makereducepulsar.py, which also uses this module,
    # does not need psutil
    import psutil

    filename = os.path.abspath(filename)

    pids = []
    for proc in psutil.process_iter(['pid', 'cmdline', 'cwd']):
        if proc.pid == os.getpid():
            continue
        cmdline, cwd = proc.info['cmdline'], proc.info['cwd']
        try:
            if os.path.basename(cmdline[0]) not in ('python', 'python3'):
                continue
            script = cmdline[1]
            if not os.path.isabs(script) and cwd is not None:
                script = os.path.join(cwd, script)
            if os.path.abspath(script) == filename:
                pids.append(proc.pid)
        except (IndexError, TypeError):
            continue
    return pids


def exit_if_running(filename):
    """
    Exit quietly if another copy of this script is already running, so that
    overlapping cron invocations are safe.
    """

    pids = find_script_pids(filename)
    if pids:
        print("%s is already running as PID %s, exiting" % (os.path.basename(filename),
                                                          ','.join(str(p) for p in pids)))
        raise SystemExit(0)


def get_pending_deletions():
    """
    Return the set of files that are queued for deletion in the recent data
    queue.
    """

    pending = set()
    for queuename in glob.glob(os.path.join(RDQ_PATH, '*')):
        try:
            with open(queuename, 'r') as fh:
                for line in fh:
                    if line.startswith('rm'):
                        pending.add(line.strip().split(None, 1)[1])
        except (OSError, IndexError):
            continue
    return pending


def is_correlator_active(hostname=None):
    """
    Return True if eLWA correlation has claimed this node.  regulatejob.py
    pauses pulsar reduction while this is the case.
    """

    if hostname is None:
        hostname = gethostname()
    flagname = hostname.replace('lwaucf', 'correlator')
    return any(os.path.exists(path % flagname) for path in CORRELATOR_FLAG_PATHS)


def is_paused(hostname=None):
    """
    Return True if regulatejob.py currently has pulsar processes on this node
    stopped.
    """

    if hostname is None:
        hostname = gethostname()
    return os.path.exists(PAUSED_PIDS_PATH % hostname)


def get_dir_size(path):
    """
    Return the total size of all files under a directory in bytes.
    """

    total = 0
    for dirpath, dirnames, filenames in os.walk(path):
        for f in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


def format_size(size):
    """
    Format a size in bytes as a human-readable string.
    """

    for units, scale in (('TB', 1024**4), ('GB', 1024**3), ('MB', 1024**2), ('kB', 1024)):
        if size >= scale:
            return "%.2f %s" % (size/scale, units)
    return "%i B" % size


def reduction_env():
    """
    Return a copy of the current environment with the settings the reduction
    tools need added (see REDUCTION_ENV).
    """

    env = dict(os.environ)
    env.update(REDUCTION_ENV)
    for var, extra in (('PATH', REDUCTION_PATH), ('LD_LIBRARY_PATH', REDUCTION_LD_LIBRARY_PATH)):
        parts = [p for p in env.get(var, '').split(os.pathsep) if p]
        env[var] = os.pathsep.join(parts + [p for p in extra if p not in parts])
    return env


def job_dir(job):
    """
    Return the working directory used to reduce a job.
    """

    return os.path.join(job['workdir'], job['psr'], str(job['mjd']))


def make_is_running(jobdir):
    """
    Return True if the make that reduce.py started in a job directory is still
    alive (including while regulatejob.py has it stopped).
    """

    try:
        with open(os.path.join(jobdir, 'make.pid'), 'r') as fh:
            os.kill(int(fh.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def make_exit_status(jobdir):
    """
    Return make's exit status from make.status in a job directory, None if
    make hasn't finished, or -1 if the status file can't be read.
    """

    try:
        with open(os.path.join(jobdir, 'make.status'), 'r') as fh:
            return int(fh.read().strip())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return -1


def write_atomic(filename, text, mode=None):
    """
    Write a file under a temporary name and then rename it, so that anything
    reading it (e.g. the web server) never sees it half written.  `mode`, if
    given, is applied before the rename.
    """

    tmpname = os.path.join(os.path.dirname(filename), '.%s.tmp' % os.path.basename(filename))
    with open(tmpname, 'w') as fh:
        fh.write(text)
    if mode is not None:
        os.chmod(tmpname, mode)
    os.replace(tmpname, filename)


def iso_utc(timestamp):
    """
    Return a Unix time as an ISO 8601 UTC string, e.g. 2026-12-18T13:21:00Z.
    """

    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

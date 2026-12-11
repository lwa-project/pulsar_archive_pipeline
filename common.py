"""
Common configuration and helpers for the LWA pulsar archive pipeline.
"""

import os
import glob
import sqlite3
from socket import gethostname

__version__ = "0.3"
__all__ = ['DATA_PATH', 'DATABASE_PATH', 'DATABASE', 'PULSARS_DATABASE', 'SKIP_FILE',
           'TZPAR_PATH', 'SCRIPT_PATH', 'RDQ_PATH', 'PAUSED_PIDS_PATH', 'CORRELATOR_FLAG_PATHS',
           'ARCHIVE_HOST', 'ARCHIVE_PATH', 'REVIEW_PATH', 'NODES', 'LARGE_PULSARS', 'LARGE_NODES',
           'MAX_SIZE_DIFF', 'MAX_JOB_SIZE', 'MIN_FILE_AGE', 'MAX_RETRIES', 'RAW_RETENTION',
           'STATUSES', 'FAILED_STATUSES', 'VERDICTS',
           'connect', 'find_script_pids', 'exit_if_running',
           'get_pending_deletions', 'is_correlator_active', 'is_paused',
           'get_dir_size', 'format_size', 'job_dir', 'reduction_env']


_BASE_PATH = os.path.dirname(os.path.abspath(__file__))

# Where the raw DRX observations from pulsar_monitoring (project LK018) arrive
DATA_PATH = "/data/network/recent_data/pulsar/LK018"

# Databases and lists that live with the code
DATABASE_PATH = os.path.join(_BASE_PATH, "database")
DATABASE = os.path.join(DATABASE_PATH, "pipeline.db")           # job tracking; not in git
PULSARS_DATABASE = os.path.join(DATABASE_PATH, "LWAPulsarsList.db")  # per-pulsar settings
SKIP_FILE = os.path.join(DATABASE_PATH, "PulsarProcessing.skip")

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

# Where review pages are written.  This is meant to be served by the web
# server on the head node (e.g. as ~pulsar/review/).
REVIEW_PATH = "/home/pulsar/public_html/review"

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

# Pulsars whose reductions need one of the larger nodes
LARGE_PULSARS = ['J0034-0534', 'J0459-0210']
LARGE_NODES = ['lwaucf1', 'lwaucf2', 'lwaucf3']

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

# Job statuses, in the order a job normally moves through them
STATUSES = ['queued', 'reducing', 'reduced', 'completed', 'cleaned', 'hold', 'discarded']

# Failure statuses and what they mean
FAILED_STATUSES = {'failed-obs': 'observation problem; the raw data is not usable',
                   'failed-r':   'reduction (make) failed',
                   'failed-v':   'output validation failed',
                   'failed-a':   'archiving (rsync) failed'}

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
    several nodes, so wait for locks instead of failing right away.
    """

    conn = sqlite3.connect(DATABASE, timeout=60)
    conn.row_factory = sqlite3.Row
    _upgrade(conn)
    return conn


# Columns added to the jobs table since it was first created, with their
# definitions
_ADDED_COLUMNS = [('attempts', 'INTEGER NOT NULL DEFAULT 0')]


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

#!/usr/bin/env python3

"""
Report on the status of the pulsar pipeline.  With --web it writes a status
page (index.html) and the same information as JSON (status.json) to WEB_PATH,
which the head node's web server publishes as ~pulsar/.

Job directories are on each node's local disk, so a node has to measure the
progress of its own reductions: --progress counts which of the Makefile's
final products exist for the jobs reducing on this node and writes the counts
to PROGRESS_FILE, where --web on any node picks them up.
"""

import os
import glob
import html
import json
import time
import tarfile
import argparse
from socket import gethostname
from datetime import datetime, timezone

from common import *
import review
import discover


# How often the status page reloads itself in a browser (seconds).  The page
# itself is rewritten by cron every 15 minutes.
REFRESH = 300

# How old the page can get before it calls itself stale (seconds).
STALE_AFTER = 3600

# The page shows some "... ago" times in bold once they are older than this
# (seconds); which ones is up to _AGO_SCRIPT.
BOLD_AFTER = 3600

# A product counts as done once it hasn't changed for this long (seconds).
SETTLED = 120

# Where each node writes the progress of its reductions (--progress).
PROGRESS_FILE = os.path.join(DATABASE_PATH, "progress-%s.json")


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def review_link(job):
    """
    Return the review page for a job, relative to WEB_PATH, or None if there
    isn't one.
    """

    page = os.path.join(review.page_dir(job['psr'], job['mjd'], job['id']), 'index.html')
    if os.path.exists(page):
        return os.path.relpath(page, WEB_PATH)
    return None


def _makefile_rules(filename):
    """
    Return the explicit rules of a Makefile as {target: [prerequisites]}.
    Pattern rules, special targets (.PHONY etc.) and variable assignments are
    skipped.
    """

    with open(filename, 'r') as fh:
        text = fh.read().replace('\\\n', ' ')
    rules = {}
    for line in text.split('\n'):
        if not line or line[0] in ('\t', '.', '#', ' ') or ':' not in line:
            continue
        target, _, deps = line.partition(':')
        if deps.startswith('=') or '%' in target:
            continue
        for t in target.split():
            rules[t] = deps.split()
    return rules


def makefile_progress(jobdir, psr):
    """
    Return (done, total) for a job: how many of the final products named by
    the 'all' target of its Makefile exist and have stopped changing.  Groups like 'pfds' are expanded
    into their files.  This counts files, not work, so it is only a rough
    guide.  Returns None if there is no Makefile.
    """

    makefile = os.path.join(jobdir, "Make_%s.psr" % psr)
    if not os.path.exists(makefile):
        return None
    rules = _makefile_rules(makefile)

    products = []
    for name in rules.get('all', []):
        # A group is a target without an extension whose prerequisites are
        # the products themselves (ar, fits, subs, dats, pfds, masks, weights).
        if '.' not in name and name in rules:
            products.extend(rules[name])
        else:
            products.append(name)
    products = list(dict.fromkeys(products))

    # A file that is still being written already exists, so only count it
    # once it has stopped changing.
    now = time.time()
    done = 0
    for p in products:
        try:
            if now - os.path.getmtime(os.path.join(jobdir, p)) > SETTLED:
                done += 1
        except OSError:
            pass
    return done, len(products)


def make_is_running(jobdir):
    """
    Return True if the make that reduce.py started for a job is still alive
    (including while regulatejob.py has it stopped).
    """

    try:
        with open(os.path.join(jobdir, 'make.pid'), 'r') as fh:
            os.kill(int(fh.read().strip()), 0)
        return True
    except (OSError, ValueError):
        return False


def make_exit_status(jobdir):
    """
    Return make's exit status from make.status, or None if it hasn't
    finished.
    """

    try:
        with open(os.path.join(jobdir, 'make.status'), 'r') as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return None


def write_progress():
    """
    Measure the progress of the jobs reducing on this node and write it to
    PROGRESS_FILE: how many final products exist, when the reduction started,
    whether make is still running, and when this was checked.  Reduced jobs
    are marked as archiving while archive.py runs: a job stays 'reduced'
    until its copy to the archive is done.
    """

    hostname = gethostname()
    conn = connect()
    rows = conn.execute("SELECT * FROM jobs WHERE status='reducing' AND node=?", (hostname,)).fetchall()
    reduced = conn.execute("SELECT * FROM jobs WHERE status='reduced' AND node=?", (hostname,)).fetchall()
    conn.close()

    progress = {}
    if reduced and find_script_pids(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'archive.py')):
        for row in reduced:
            progress[str(row['id'])] = {'archiving': True, 'checked': iso(time.time())}

    for row in rows:
        jobdir = job_dir(row)
        counts = makefile_progress(jobdir, row['psr'])
        if counts is None:
            continue
        # The Makefile is written when the reduction starts (retries reuse it).
        started = os.path.getmtime(os.path.join(jobdir, "Make_%s.psr" % row['psr']))
        progress[str(row['id'])] = {'done':    counts[0],
                                    'total':   counts[1],
                                    'started': iso(started),
                                    'running': make_is_running(jobdir),
                                    'exit':    make_exit_status(jobdir),
                                    'checked': iso(time.time())}

    filename = PROGRESS_FILE % hostname
    tmpname = filename + '.tmp'
    with open(tmpname, 'w') as fh:
        json.dump(progress, fh)
    os.replace(tmpname, filename)


def read_progress():
    """
    Return the progress written by every node, as {job id: {...}}.
    """

    progress = {}
    for hostname in NODES:
        try:
            with open(PROGRESS_FILE % hostname, 'r') as fh:
                for job_id, counts in json.load(fh).items():
                    progress[int(job_id)] = counts
        except (OSError, ValueError):
            pass
    return progress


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


def find_arriving(conn):
    """
    Return the observations in DATA_PATH that discover.py is still waiting
    on because their files are being copied in, and those that have finished
    copying but that discover.py hasn't queued yet (it runs hourly).
    """

    arriving = []
    for psr, mjd, files, state, job in discover.scan(conn):
        if state not in ('arriving', 'ready'):
            continue
        expected = expected_sizes(os.path.dirname(files[0]))
        sizes, mtimes = [], []
        for f in files:
            try:
                st = os.stat(f)
                sizes.append(st.st_size)
                mtimes.append(st.st_mtime)
            except OSError:
                pass
        arriving.append({'psr':      psr,
                         'mjd':      mjd,
                         'files':    [os.path.basename(f) for f in files],
                         'size':     sum(sizes),
                         'expected': sum(expected.get(os.path.basename(f), 0) for f in files) \
                                     if all(os.path.basename(f) in expected for f in files) else None,
                         'readable': all(os.access(f, os.R_OK) for f in files),
                         'ready':    state == 'ready',
                         'modified': iso(max(mtimes)) if mtimes else None})
    return arriving


def collect(days):
    """
    Return the status of the nodes and of every job that is still in progress
    or that changed in the last `days` days.
    """

    conn = connect()
    rows = conn.execute("""SELECT * FROM jobs
                            WHERE updated>? OR status IN ('queued', 'reducing', 'reduced', 'hold')
                               OR status LIKE 'failed-%'
                            ORDER BY mjd, id""", (time.time() - days*86400,)).fetchall()
    try:
        arriving = find_arriving(conn)
    except Exception as e:
        # The raw data area is on the network; don't let it stop the report.
        print("Could not scan %s: %s" % (DATA_PATH, e))
        arriving = []
    conn.close()
    progress = read_progress()

    jobs = []
    position = 0
    for row in rows:
        if row['status'] == 'queued':
            # reduce.py takes queued jobs in this same order (mjd, id)
            position += 1
        jobs.append({'id':      row['id'],
                     'psr':     row['psr'],
                     'mjd':     row['mjd'],
                     'mode':    row['mode'],
                     'status':  row['status'],
                     'reason':  row['reason'],
                     'node':    row['node'],
                     'size':    row['size'],
                     'retries': max(row['attempts'] - 1, 0),
                     'updated': iso(row['updated']),
                     'verdict': VERDICTS.get(row['status'], 'pending'),
                     'queue':   position if row['status'] == 'queued' else None,
                     'review':  review_link(row),
                     'acked':   iso(row['acked']) if row['acked'] else None,
                     'ack_note': row['ack_note'],
                     'progress': progress.get(row['id']) if row['status'] in ('reducing', 'reduced') else None})

    nodes = []
    for hostname in sorted(NODES):
        current = [j for j in jobs if j['status'] == 'reducing' and j['node'] == hostname]
        nodes.append({'node':       hostname,
                      'correlator': is_correlator_active(hostname),
                      'paused':     is_paused(hostname),
                      'jobs':       [j['id'] for j in current],
                      'pulsars':    [j['psr'] for j in current]})

    return {'generated': iso(time.time()), 'nodes': nodes, 'jobs': jobs, 'arriving': arriving}


# Styling follows the LWA OpScreen pages (colors, cards, status cells, and the
# light/dark toggle), but everything is inline: the page loads nothing from
# other servers.
_STYLE = """
:root {
  --bg-primary: #f7f4ee; --bg-card: #ffffff; --border-card: #d6cfc3;
  --text-primary: #1a1d24; --text-secondary: #5a6478; --text-muted: #8892a6;
  --accent: #c08b3e; --accent-dim: #a87432;
  --status-booting: #2563ab; --status-normal: #1a7a42; --status-warning: #aa8d2e;
  --status-error: #a63d3d; --status-shutdown: #5a6577;
  --status-booting-bg: rgba(37, 99, 235, 0.08); --status-normal-bg: rgba(22, 163, 74, 0.08);
  --status-warning-bg: rgba(202, 138, 4, 0.08); --status-error-bg: rgba(220, 38, 38, 0.08);
  --status-shutdown-bg: rgba(107, 114, 128, 0.06);
  --header-bg: #0b1a2e; --header-text: #e8ecf2; --header-border: #1a2d4a;
  --font-mono: 'SFMono-Regular', 'Menlo', 'Consolas', 'Courier New', monospace;
  --font-body: 'Source Sans 3', 'Helvetica Neue', Arial, sans-serif;
  --font-heading: 'DM Sans', 'Helvetica Neue', Arial, sans-serif;
  --radius: 6px; --radius-lg: 10px;
  --shadow-card: 0 1px 4px rgba(0, 0, 0, 0.06), 0 0 0 1px var(--border-card);
  --shadow-header: 0 2px 12px rgba(0, 0, 0, 0.1);
}
[data-theme="dark"] {
  --bg-primary: #070e1e; --bg-card: #122240; --border-card: #1a2d4a;
  --text-primary: #dfe6f0; --text-secondary: #7e8da6; --text-muted: #4a5872;
  --accent: #d9a24e; --accent-dim: #c08b3e;
  --status-booting: #93b8f7; --status-normal: #7dcea0; --status-warning: #d4a94a;
  --status-error: #e48a8a; --status-shutdown: #8893a4;
  --status-booting-bg: rgba(59, 130, 246, 0.12); --status-normal-bg: rgba(34, 197, 94, 0.1);
  --status-warning-bg: rgba(234, 179, 8, 0.1); --status-error-bg: rgba(239, 68, 68, 0.1);
  --status-shutdown-bg: rgba(107, 114, 128, 0.12);
  --header-text: #dfe6f0;
  --shadow-card: 0 4px 24px rgba(0, 0, 0, 0.4), 0 0 0 1px var(--border-card);
  --shadow-header: 0 2px 20px rgba(0, 0, 0, 0.5);
}
*, *::before, *::after { box-sizing: border-box; }
body { background: var(--bg-primary); color: var(--text-primary); font-family: var(--font-body);
       font-size: 14px; line-height: 1.6; margin: 0; padding: 0 0 40px 0; }
a { color: var(--accent); text-decoration: none; }
a:hover { color: var(--accent-dim); }
.topbar { position: sticky; top: 0; z-index: 10; display: flex; align-items: center;
          justify-content: space-between; gap: 12px; height: 48px; padding: 0 20px;
          background: var(--header-bg); border-bottom: 1px solid var(--header-border);
          box-shadow: var(--shadow-header); }
.topbar h1 { color: var(--header-text); font-family: var(--font-heading); font-size: 1rem;
             font-weight: 700; margin: 0; white-space: nowrap; }
.topbar .right { display: flex; align-items: center; gap: 14px; color: var(--header-text);
                 font-family: var(--font-mono); font-size: 12px; }
.topbar .right a { color: var(--header-text); opacity: 0.8; }
.topbar .right a:hover { opacity: 1; }
.theme-toggle { background: transparent; border: 1px solid var(--header-border); border-radius: var(--radius);
                padding: 4px 10px; cursor: pointer; color: var(--header-text); font-family: var(--font-mono);
                font-size: 12px; }
.theme-toggle:hover { border-color: var(--accent); color: var(--accent); }
.content { max-width: 1100px; width: calc(100% - 32px); margin: 20px auto; padding: 24px;
           background: var(--bg-card); box-shadow: var(--shadow-card); border-radius: var(--radius-lg); }
h2 { color: var(--accent); font-family: var(--font-heading); font-size: 1.05rem; font-weight: 700;
     letter-spacing: 0.03em; text-transform: uppercase; margin: 0 0 16px 0; padding-bottom: 10px;
     border-bottom: 1px solid var(--border-card); }
h2 .count { color: var(--text-muted); font-weight: 600; }
p { margin: 0 0 12px 0; }
table { border-collapse: collapse; margin: 8px 0; width: 100%; font-size: 13px; }
td, th { border: 1px solid var(--border-card); padding: 7px 12px; text-align: left; vertical-align: top; }
th { background: var(--bg-primary); color: var(--text-secondary); font-family: var(--font-mono); font-size: 11px;
     font-weight: 700; text-transform: uppercase; letter-spacing: 0.06em; }
td { color: var(--text-primary); font-family: var(--font-mono); font-size: 12px; white-space: nowrap; }
td.reason { max-width: 28em; overflow: hidden; text-overflow: ellipsis; }
.info { border-bottom: 1px dotted currentColor; cursor: help; }
td.n, th.n { text-align: right; }
td.booting { background: var(--status-booting-bg); color: var(--status-booting); border-left: 3px solid var(--status-booting); }
td.normal  { background: var(--status-normal-bg); color: var(--status-normal); border-left: 3px solid var(--status-normal); }
td.warning { background: var(--status-warning-bg); color: var(--status-warning); border-left: 3px solid var(--status-warning); }
td.error   { background: var(--status-error-bg); color: var(--status-error); border-left: 3px solid var(--status-error); }
td.idle    { background: var(--status-shutdown-bg); color: var(--text-secondary); }
.muted { color: var(--text-muted); }
.summary { display: flex; flex-wrap: wrap; gap: 12px; }
.summary div { flex: 1 1 120px; padding: 10px 14px; border-radius: var(--radius); background: var(--bg-primary);
               border-left: 3px solid var(--border-card); }
.summary b { display: block; font-family: var(--font-heading); font-size: 1.5rem; line-height: 1.2; }
.summary span { color: var(--text-secondary); font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; }
.summary .error { border-left-color: var(--status-error); } .summary .error b { color: var(--status-error); }
.summary .booting { border-left-color: var(--status-booting); } .summary .booting b { color: var(--status-booting); }
.summary .normal { border-left-color: var(--status-normal); } .summary .normal b { color: var(--status-normal); }
.bar { display: inline-block; vertical-align: middle; width: 120px; height: 8px; margin-right: 8px;
       border-radius: 4px; background: var(--status-shutdown-bg); box-shadow: inset 0 0 0 1px var(--border-card);
       overflow: hidden; }
.bar span { display: block; height: 100%; background: var(--status-booting); }
.stale { max-width: 1100px; width: calc(100% - 32px); margin: 20px auto 0 auto; padding: 10px 16px;
         border-radius: var(--radius); background: var(--status-error-bg); color: var(--status-error);
         border-left: 3px solid var(--status-error); }
"""

# Same storage key and default as the OpScreen theme script, so the toggle
# behaves the same way.
_THEME_SCRIPT = """
(function() {
  var KEY = 'opscreen-theme';
  function get() { try { var t = localStorage.getItem(KEY); if (t === 'dark' || t === 'light') return t; } catch (e) {} return 'light'; }
  function apply(t) {
    document.documentElement.setAttribute('data-theme', t);
    var b = document.getElementById('theme-toggle-btn');
    if (b) b.innerHTML = t === 'dark' ? '&#9788; Light' : '&#9790; Dark';
  }
  apply(get());
  document.addEventListener('DOMContentLoaded', function() {
    apply(get());
    document.getElementById('theme-toggle-btn').onclick = function() {
      var t = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      apply(t); try { localStorage.setItem(KEY, t); } catch (e) {}
    };
  });
})();
"""

# Fills in the "... ago" spans the way OpScreen words them ("2 hours, 5
# minutes") and keeps them current between reloads.  Each span says what its
# time is (data-what); the times that should keep moving (the page itself, a
# reduction's progress check, a failed job's last change and a file still
# being copied in) are bold once they are over BOLD_AFTER seconds old.
# Waiting in the queue, finishing or being acknowledged long ago is normal.
_AGO_SCRIPT = """
var BOLD_WHEN_OLD = {'generated': 1, 'checked': 1, 'updated': 1, 'changed': 1};
function ageString(age) {
  function u(n, w) { return n + ' ' + w + (n == 1 ? '' : 's'); }
  var d = Math.floor(age / 86400), h = Math.floor(age / 3600) % 24, m = Math.floor(age / 60) % 60;
  if (d > 0) return u(d, 'day') + ', ' + u(h, 'hour');
  if (h > 0) return u(h, 'hour') + ', ' + u(m, 'minute');
  return u(m, 'minute');
}
function updateAges() {
  var spans = document.querySelectorAll('span.ago');
  for (var i = 0; i < spans.length; i++) {
    var age = Math.max(0, (Date.now() - Date.parse(spans[i].getAttribute('data-t'))) / 1000);
    spans[i].textContent = ageString(age) + ' ago';
    var bold = BOLD_WHEN_OLD[spans[i].getAttribute('data-what')] && age > BOLD_AFTER;
    spans[i].style.fontWeight = bold ? 'bold' : '';
  }
}
document.addEventListener('DOMContentLoaded', function() { updateAges(); setInterval(updateAges, 30000); });
""".replace('BOLD_AFTER', str(BOLD_AFTER))

# How each mode is shown.  'combined' jobs have both beam files and are
# reduced per tuning and with all tunings combined.
MODE_LABELS = {'combined': 'dual beam', 'single': 'single beam'}

# OpScreen status cell class for each job status.
STATUS_CLASSES = {'queued':    'idle',
                  'reducing':  'booting',
                  'reduced':   'booting',
                  'hold':      'warning',
                  'completed': 'normal',
                  'cleaned':   'normal',
                  'discarded': 'idle'}


def _status_class(status):
    return 'error' if status.startswith('failed-') else STATUS_CLASSES.get(status, '')


def _with_tip(text, lines):
    """
    Return `text` (HTML) with `lines` as its tooltip, if there are any.
    """

    if not lines:
        return text
    return "<span class='info' title='%s'>%s</span>" % ('&#10;'.join(html.escape(l, quote=True) for l in lines), text)


def _reducing_state(job):
    """
    Return the status cell for a job in the Reducing table.  A 'reducing' job
    whose make has finished waits for reduce.py to notice: it then becomes
    'reduced', or is retried if make failed.  The job's reason (e.g. why it
    is being retried) is in the cell's tooltip.
    """

    progress = job.get('progress') or {}
    tip = []
    if job['status'] == 'reducing' and not progress.get('running', True):
        # reduce.py picks this up at its next run (hourly)
        if progress.get('exit') == 0:
            cls, label = 'booting', 'make done'
        elif progress.get('exit') is not None:
            cls, label = 'warning', 'make failed (%i)' % progress['exit']
        else:
            cls, label = 'warning', 'make stopped'
    elif job['status'] == 'reduced':
        cls, label = ('normal', 'archiving') if progress.get('archiving') else ('booting', 'reduced')
    else:
        cls, label = _status_class(job['status']), html.escape(job['status'])
    if job.get('reason'):
        tip.append(job['reason'])
    return cls, _with_tip(label, tip)


def _ack_cell(job):
    """
    Return the Acknowledged cell for a finished job: when its reduction was
    acknowledged, or that it is still waiting (its raw data are kept until
    then).
    """

    if job['acked']:
        return 'normal', "<span title='%s'>%s</span>" % (html.escape(job['ack_note'] or ''), _ago(job['acked'], 'acked'))
    if job['status'] == 'completed':
        return 'booting', 'awaiting'
    return '', ''


def _ago(timestamp, what):
    """
    Return a "... ago" span for an ISO timestamp.  `what` says what the time
    is (e.g. 'queued' or 'checked'); the script in the page fills in the age,
    as OpScreen does, and decides from `what` whether an old time is shown in
    bold.  Without the script it shows the time itself.
    """

    t = html.escape(timestamp)
    shown = t.replace('T', ' ').rstrip('Z')
    return "<span class='ago' data-t='%s' data-what='%s' title='%s UTC'>%s UTC</span>" % (t, html.escape(what), shown, shown)


# The columns a job table can have: (heading, header class, cell function).
# A cell function returns (td class, HTML).
_COLUMNS = {
    'queue':    ('#',        'n', lambda j: ('n', '%i' % j['queue'])),
    'id':       ('ID',       'n', lambda j: ('n', '%i' % j['id'])),
    'psr':      ('Pulsar',   '',  lambda j: ('', html.escape(j['psr']))),
    'mjd':      ('MJD',      'n', lambda j: ('n', '%i' % j['mjd'])),
    'mode':     ('Mode',     '',  lambda j: ('', html.escape(MODE_LABELS.get(j['mode'], j['mode'] or '')))),
    'status':   ('Status',   '',  lambda j: (_status_class(j['status']), html.escape(j['status']))),
    'node':     ('Node',     '',  lambda j: ('', html.escape(j['node'] or ''))),
    'progress': ('Products', '',  lambda j: ('', _progress_bar(j.get('progress')))),
    'retries':  ('Retries',  'n', lambda j: ('n', '%i' % j['retries'] if j['retries'] else '')),
    'size':     ('Size',     'n', lambda j: ('n', format_size(j['size']) if j['size'] else '')),
    'updated':  ('Updated',  '',  lambda j: ('', _ago(j['updated'], 'updated'))),
    'finished': ('Updated',  '',  lambda j: ('', _ago(j['updated'], 'finished'))),
    'started':  ('Started',  '',  lambda j: ('', _ago(j['progress']['started'], 'started') if (j.get('progress') or {}).get('started') else '')),
    'checked':  ('Updated',  '',  lambda j: ('', _ago(j['progress']['checked'], 'checked') if j.get('progress') else _ago(j['updated'], 'updated'))),
    'state':    ('Status',   '',  lambda j: _reducing_state(j)),
    'queued':   ('Queued',   '',  lambda j: ('', _ago(j['updated'], 'queued'))),
    'verdict':  ('Verdict',  '',  lambda j: ('', html.escape(j['verdict']))),
    'review':   ('Review',   '',  lambda j: ('', "<a href='%s'>page</a>" % html.escape(j['review']) if j['review'] else '')),
    'ack':      ('Acknowledged', '', lambda j: _ack_cell(j)),
    'reason':   ('Reason',   '',  lambda j: ('reason', _with_tip(html.escape(j['reason'] or ''), [j['reason']] if j['reason'] else []))),
}

# Columns that are left out of a table when no job in it has a value.
_OPTIONAL = ('retries', 'size', 'review', 'reason')


def _job_table(jobs, columns):
    """
    Return the HTML of a job table with the given columns (keys of _COLUMNS).
    """

    cells = [[_COLUMNS[c][2](j) for c in columns] for j in jobs]
    keep = [i for i, c in enumerate(columns) if c not in _OPTIONAL or any(row[i][1] for row in cells)]

    out = ["<table><tr>%s</tr>" % ''.join("<th class='%s'>%s</th>" % (_COLUMNS[columns[i]][1], _COLUMNS[columns[i]][0])
                                          for i in keep)]
    for row in cells:
        out.append("<tr>%s</tr>" % ''.join("<td class='%s'>%s</td>" % row[i] for i in keep))
    out.append("</table>")
    return out


def _pct(progress):
    if not progress or not progress.get('total'):
        return None
    return 100.0*progress['done']/progress['total']


def _progress_bar(progress):
    """
    Return a progress bar and percentage for a job's progress, or '' if it
    hasn't been measured.
    """

    if _pct(progress) is None:
        return "<span class='muted'>&ndash;</span>"
    pct = _pct(progress)
    return ("<span class='bar' title='%i of %i final products, checked %s'><span style='width:%.0f%%'></span></span>%.0f%%"
            % (progress['done'], progress['total'], html.escape(progress['checked']), pct, pct))


def _card(title, count, body):
    head = "<h2>%s" % title
    if count is not None:
        head += " <span class='count'>(%i)</span>" % count
    return ["<div class='content'>", head + "</h2>"] + body + ["</div>"]


def render(status):
    """
    Return the status page as HTML.
    """

    e = html.escape
    jobs = status['jobs']
    attention = [j for j in jobs if j['status'].startswith('failed-') or j['status'] == 'hold']
    running = [j for j in jobs if j['status'] in ('reducing', 'reduced')]
    queued = [j for j in jobs if j['status'] == 'queued']
    finished = [j for j in jobs if j['status'] in ('completed', 'cleaned', 'discarded')]
    finished.sort(key=lambda j: j['updated'], reverse=True)

    out = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           "<meta http-equiv='refresh' content='%i'>" % REFRESH,
           "<title>Pulsar Pipeline</title><style>%s</style><script>%s</script></head><body>" % (_STYLE, _THEME_SCRIPT),
           "<div class='topbar'><h1>LWA Pulsar Pipeline</h1><div class='right'>"
           "<span>Updated %s</span><a href='review/index.html'>Review</a><a href='status.json'>JSON</a>"
           "<button class='theme-toggle' id='theme-toggle-btn'>&#9790; Dark</button></div></div>" % _ago(status['generated'], 'generated')]
    # The page is static, so the browser has to notice when cron stops
    # rewriting it.
    out.append("<div class='stale' id='stale' style='display:none'>This page has not been updated for "
               "<span id='age'></span>. Check the report.py cron job.</div>")
    out.append("<script>%s</script>" % _AGO_SCRIPT)
    out.append("<script>var gen=Date.parse('%s');var age=(Date.now()-gen)/1000;"
               "if(age>%i){document.getElementById('stale').style.display='block';"
               "document.getElementById('age').textContent=Math.round(age/60)+' minutes';}</script>"
               % (e(status['generated']), STALE_AFTER))

    arriving = status.get('arriving', [])
    summary = [("Reducing", len(running), 'booting'), ("Queued", len(queued), ''), ("Arriving", len(arriving), ''),
               ("Needs attention", len(attention), 'error' if attention else ''),
               ("Finished, %i days" % status['days'], len(finished), 'normal' if finished else '')]
    body = ["<div class='summary'>"]
    for label, n, cls in summary:
        body.append("<div class='%s'><b>%i</b><span>%s</span></div>" % (cls, n, e(label)))
    body.append("</div>")
    out += _card("Overview", None, body)

    body = ["<table><tr><th>Node</th><th>State</th><th>Reducing</th></tr>"]
    for node in status['nodes']:
        if node['correlator']:
            state, cls = 'correlating', 'warning'
        else:
            state, cls = 'up', 'normal'
        if node['paused']:
            state, cls = state + ', reduction paused', 'warning'
        if node['pulsars']:
            current = ', '.join(e(psr) for psr in node['pulsars'])
        else:
            current = "<span class='muted'>idle</span>"
        body.append("<tr><td>%s</td><td class='%s'>%s</td><td>%s</td></tr>" % (e(node['node']), cls, e(state), current))
    body.append("</table>")
    out += _card("Nodes", None, body)

    if attention:
        out += _card("Needs attention", len(attention),
                     ["<p>Failed or held jobs wait for someone to look at them. See Day-to-Day "
                      "Operation in the README.</p>"] + _job_table(attention, ('id', 'psr', 'mjd', 'mode', 'status', 'node', 'retries',
                                                              'updated', 'verdict', 'review', 'reason')))

    out += _card("Reducing", len(running),
                 _job_table(running, ('psr', 'mjd', 'mode', 'node', 'state', 'progress',
                                                    'retries', 'started', 'checked')) if running else ["<p class='muted'>Nothing is being reduced.</p>"])
    out += _card("Queued", len(queued),
                 _job_table(queued, ('queue', 'psr', 'mjd', 'mode', 'queued', 'reason')) if queued else ["<p class='muted'>The queue is empty.</p>"])
    if arriving:
        body = ["<p>Raw data being copied in. <code>discover.py</code> queues an observation at its next "
                "hourly run once its files are readable and have been unchanged for %i minutes.</p>" % (MIN_FILE_AGE // 60),
                "<table><tr><th>Pulsar</th><th class='n'>MJD</th><th class='n'>Beams</th><th>Copied</th>"
                "<th>Last changed</th><th>Note</th></tr>"]
        for a in arriving:
            if a.get('ready'):
                note = 'copied, waiting for discover.py'
            elif not a.get('readable', True):
                note = 'not yet readable'
            else:
                note = ''
            if a.get('ready'):
                copied = ("<span class='bar'><span style='width:100%%'></span></span>%s" % format_size(a['size']))
            elif a.get('expected'):
                pct = min(100.0, 100.0*a['size']/a['expected'])
                copied = ("<span class='bar' title='%s of about %s'><span style='width:%.0f%%'></span></span>%.0f%% of %s"
                          % (format_size(a['size']), format_size(a['expected']), pct, pct, format_size(a['expected'])))
            else:
                copied = format_size(a['size'])
            body.append("<tr><td>%s</td><td class='n'>%i</td><td class='n' title='%s'>%i</td><td>%s</td><td>%s</td>"
                        "<td class='reason'>%s</td></tr>"
                        % (e(a['psr']), a['mjd'], e(', '.join(a['files'])), len(a['files']),
                           copied, _ago(a['modified'], 'copied' if a.get('ready') else 'changed') if a['modified'] else '', note))
        body.append("</table>")
    else:
        body = ["<p class='muted'>Nothing is being copied in.</p>"]
    out += _card("Arriving", len(arriving), body)

    out += _card("Finished in the last %i days" % status['days'], len(finished),
                 _job_table(finished, ('id', 'psr', 'mjd', 'mode', 'status', 'node', 'size',
                                                      'finished', 'verdict', 'review', 'ack', 'reason')) if finished else ["<p class='muted'>None.</p>"])

    out.append("</body></html>")
    return '\n'.join(out)


def write_web(status, root=None):
    """
    Write index.html and status.json to `root` (default WEB_PATH).  Each file
    is written under a temporary name and then renamed, so the web server
    never serves a partial file.
    """

    root = WEB_PATH if root is None else root
    os.makedirs(root, exist_ok=True)
    for name, content in (('status.json', json.dumps(status, indent=2)),
                          ('index.html', render(status))):
        tmpname = os.path.join(root, '.%s.tmp' % name)
        with open(tmpname, 'w') as fh:
            fh.write(content)
        os.chmod(tmpname, 0o644)
        os.replace(tmpname, os.path.join(root, name))


def main(args):
    if args.progress:
        write_progress()
        if not (args.web or args.json):
            return

    status = collect(args.days)
    status['days'] = args.days

    if args.web:
        write_web(status, args.output)
    elif args.json:
        print(json.dumps(status, indent=2))
    else:
        print("Nodes:")
        for node in status['nodes']:
            state = 'correlating' if node['correlator'] else 'up'
            if node['paused']:
                state += ', reduction paused'
            print("  %-8s %-30s %s" % (node['node'], state,
                                       'job %s' % ','.join(str(j) for j in node['jobs']) if node['jobs'] else 'idle'))
        print("")
        print("Jobs:")
        print("  %4s  %-12s %5s  %-8s  %-10s  %-8s  %7s  %-8s  %s" % ('ID', 'Pulsar', 'MJD', 'Mode', 'Status', 'Node',
                                                                    'Retries', 'Verdict', 'Reason'))
        for job in status['jobs']:
            print("  %4i  %-12s %5i  %-8s  %-10s  %-8s  %7s  %-8s  %s" % (job['id'], job['psr'], job['mjd'], job['mode'],
                                                                        job['status'], job['node'] or '',
                                                                        job['retries'] or '', job['verdict'],
                                                                        job['reason'] or ''))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Display the status of the pulsar pipeline",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-d', '--days', type=int, default=30,
                        help='also include finished jobs that changed within this many days')
    parser.add_argument('-j', '--json', action='store_true',
                        help='print the report as JSON')
    parser.add_argument('-w', '--web', action='store_true',
                        help='write the status page (index.html) and status.json for the web server')
    parser.add_argument('-p', '--progress', action='store_true',
                        help="measure the progress of this node's reductions for the status page")
    parser.add_argument('-o', '--output', type=str,
                        help='directory to write the --web pages to instead of WEB_PATH')
    args = parser.parse_args()
    main(args)

#!/usr/bin/env python3

"""
Report on the status of the pulsar pipeline.  With --web it writes a status
page (index.html) and the same information as JSON (status.json) to WEB_PATH,
which the head node's web server publishes as ~pulsar/.
"""

import os
import html
import json
import time
import argparse
from datetime import datetime, timezone

from common import *
import review


# How often the status page reloads itself in a browser (seconds).  The page
# itself is rewritten by cron every 15 minutes.
REFRESH = 300

# How old the page can get before it calls itself stale (seconds).
STALE_AFTER = 3600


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
    conn.close()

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
                     'review':  review_link(row)})

    nodes = []
    for hostname in sorted(NODES):
        current = [j['id'] for j in jobs if j['status'] == 'reducing' and j['node'] == hostname]
        nodes.append({'node':       hostname,
                      'correlator': is_correlator_active(hostname),
                      'paused':     is_paused(hostname),
                      'jobs':       current})

    return {'generated': iso(time.time()), 'nodes': nodes, 'jobs': jobs}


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
td.reason { white-space: normal; word-break: break-word; }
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


def _job_table(jobs, columns):
    """
    Return the HTML of a job table.  `columns` picks which of the optional
    columns to show.
    """

    e = html.escape
    head = ["<th class='n'>ID</th>", "<th>Pulsar</th>", "<th class='n'>MJD</th>", "<th>Mode</th>", "<th>Status</th>"]
    if 'queue' in columns:
        head.insert(0, "<th class='n'>#</th>")
    if 'node' in columns:
        head.append("<th>Node</th>")
    head += ["<th class='n'>Retries</th>", "<th class='n'>Size</th>", "<th>Updated (UTC)</th>"]
    if 'verdict' in columns:
        head.append("<th>Verdict</th>")
    head += ["<th>Review</th>", "<th>Reason</th>"]

    out = ["<table><tr>%s</tr>" % ''.join(head)]
    for j in jobs:
        cells = ["<td class='n'>%i</td>" % j['id'], "<td>%s</td>" % e(j['psr']), "<td class='n'>%i</td>" % j['mjd'],
                 "<td>%s</td>" % e(MODE_LABELS.get(j['mode'], j['mode'] or '')),
                 "<td class='%s'>%s</td>" % (_status_class(j['status']), e(j['status']))]
        if 'queue' in columns:
            cells.insert(0, "<td class='n'>%i</td>" % j['queue'])
        if 'node' in columns:
            cells.append("<td>%s</td>" % e(j['node'] or ''))
        cells += ["<td class='n'>%s</td>" % (j['retries'] or ''),
                  "<td class='n'>%s</td>" % (format_size(j['size']) if j['size'] else ''),
                  "<td>%s</td>" % e(j['updated'].replace('T', ' ').rstrip('Z'))]
        if 'verdict' in columns:
            cells.append("<td>%s</td>" % e(j['verdict']))
        cells += ["<td>%s</td>" % ("<a href='%s'>page</a>" % e(j['review']) if j['review'] else ''),
                  "<td class='reason'>%s</td>" % e(j['reason'] or '')]
        out.append("<tr>%s</tr>" % ''.join(cells))
    out.append("</table>")
    return out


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

    generated = status['generated'].replace('T', ' ').rstrip('Z')
    out = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
           "<meta name='viewport' content='width=device-width, initial-scale=1'>",
           "<meta http-equiv='refresh' content='%i'>" % REFRESH,
           "<title>Pulsar Pipeline</title><style>%s</style><script>%s</script></head><body>" % (_STYLE, _THEME_SCRIPT),
           "<div class='topbar'><h1>LWA Pulsar Pipeline</h1><div class='right'>"
           "<span>Updated %s UTC</span><a href='review/index.html'>Review</a><a href='status.json'>JSON</a>"
           "<button class='theme-toggle' id='theme-toggle-btn'>&#9790; Dark</button></div></div>" % e(generated)]
    # The page is static, so the browser has to notice when cron stops
    # rewriting it.
    out.append("<div class='stale' id='stale' style='display:none'>This page has not been updated for "
               "<span id='age'></span>. Check the report.py cron job.</div>")
    out.append("<script>var gen=Date.parse('%s');var age=(Date.now()-gen)/1000;"
               "if(age>%i){document.getElementById('stale').style.display='block';"
               "document.getElementById('age').textContent=Math.round(age/60)+' minutes';}</script>"
               % (e(status['generated']), STALE_AFTER))

    summary = [("Reducing", len(running), 'booting'), ("Queued", len(queued), ''),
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
        if node['jobs']:
            current = ', '.join('job %i' % i for i in node['jobs'])
        else:
            current = "<span class='muted'>idle</span>"
        body.append("<tr><td>%s</td><td class='%s'>%s</td><td>%s</td></tr>" % (e(node['node']), cls, e(state), current))
    body.append("</table>")
    out += _card("Nodes", None, body)

    if attention:
        out += _card("Needs attention", len(attention),
                     ["<p>Failed or held jobs wait for someone to look at them. See Day-to-Day "
                      "Operation in the README.</p>"] + _job_table(attention, ('node', 'verdict')))

    out += _card("Reducing", len(running),
                 _job_table(running, ('node',)) if running else ["<p class='muted'>Nothing is being reduced.</p>"])
    out += _card("Queued", len(queued),
                 _job_table(queued, ('queue',)) if queued else ["<p class='muted'>The queue is empty.</p>"])
    out += _card("Finished in the last %i days" % status['days'], len(finished),
                 _job_table(finished, ('node', 'verdict')) if finished else ["<p class='muted'>None.</p>"])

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
    parser.add_argument('-o', '--output', type=str,
                        help='directory to write the --web pages to instead of WEB_PATH')
    args = parser.parse_args()
    main(args)

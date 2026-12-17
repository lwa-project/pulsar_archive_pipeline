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


_STYLE = review._STYLE + """
.stale { background: #ffebee; border-left: 4px solid #c62828; padding: 0.5em 1em; margin-bottom: 1.5em; }
.muted { color: #777; }
"""


def _job_table(jobs, columns):
    """
    Return the HTML rows of a job table.  `columns` picks which of the
    optional columns to show.
    """

    e = html.escape
    head = ["<th>ID</th>", "<th class='l'>Pulsar</th>", "<th>MJD</th>", "<th class='l'>Mode</th>",
            "<th class='l'>Status</th>"]
    if 'queue' in columns:
        head.insert(0, "<th>#</th>")
    if 'node' in columns:
        head.append("<th class='l'>Node</th>")
    head += ["<th>Retries</th>", "<th>Size</th>", "<th class='l'>Updated (UTC)</th>"]
    if 'verdict' in columns:
        head.append("<th class='l'>Verdict</th>")
    head += ["<th class='l'>Review</th>", "<th class='l'>Reason</th>"]

    out = ["<table><tr>%s</tr>" % ''.join(head)]
    for j in jobs:
        cells = ["<td>%i</td>" % j['id'], "<td class='l'>%s</td>" % e(j['psr']), "<td>%i</td>" % j['mjd'],
                 "<td class='l'>%s</td>" % e(j['mode'] or ''), "<td class='l'>%s</td>" % e(j['status'])]
        if 'queue' in columns:
            cells.insert(0, "<td>%i</td>" % j['queue'])
        if 'node' in columns:
            cells.append("<td class='l'>%s</td>" % e(j['node'] or ''))
        cells += ["<td>%s</td>" % (j['retries'] or ''),
                  "<td>%s</td>" % (format_size(j['size']) if j['size'] else ''),
                  "<td class='l'>%s</td>" % e(j['updated'].replace('T', ' ').rstrip('Z'))]
        if 'verdict' in columns:
            cells.append("<td class='l'>%s</td>" % e(j['verdict']))
        cells += ["<td class='l'>%s</td>" % ("<a href='%s'>page</a>" % e(j['review']) if j['review'] else ''),
                  "<td class='l'>%s</td>" % e(j['reason'] or '')]
        out.append("<tr%s>%s</tr>" % (" class='flagged'" if j['status'].startswith('failed-') else '', ''.join(cells)))
    out.append("</table>")
    return out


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
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'>",
           "<meta http-equiv='refresh' content='%i'>" % REFRESH,
           "<title>Pulsar pipeline status</title><style>%s</style></head><body>" % _STYLE,
           "<h1>Pulsar pipeline status</h1>",
           "<p>Updated %s UTC (every 15 minutes). <a href='review/index.html'>Review pages</a> &middot; "
           "<a href='status.json'>status.json</a></p>" % e(generated)]
    # The page is static, so the browser has to notice when cron stops
    # rewriting it.
    out.append("<div class='stale' id='stale' style='display:none'>This page has not been updated for "
               "<span id='age'></span>. Check the report.py cron job.</div>")
    out.append("<script>var gen=Date.parse('%s');var age=(Date.now()-gen)/1000;"
               "if(age>%i){document.getElementById('stale').style.display='block';"
               "document.getElementById('age').textContent=Math.round(age/60)+' minutes';}</script>"
               % (e(status['generated']), STALE_AFTER))

    out.append("<h2>Nodes</h2><table><tr><th class='l'>Node</th><th class='l'>State</th><th class='l'>Reducing</th></tr>")
    for node in status['nodes']:
        state = 'correlating' if node['correlator'] else 'available'
        if node['paused']:
            state += ', reduction paused'
        current = ', '.join('job %i' % i for i in node['jobs']) or "<span class='muted'>idle</span>"
        out.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td class='l'>%s</td></tr>"
                   % (e(node['node']), e(state), current))
    out.append("</table>")

    if attention:
        out.append("<h2>Needs attention (%i)</h2>" % len(attention))
        out.append("<p>Failed or held jobs wait for someone to look at them. See Day-to-Day "
                   "Operation in the README.</p>")
        out += _job_table(attention, ('node', 'verdict'))

    out.append("<h2>Reducing (%i)</h2>" % len(running))
    out += _job_table(running, ('node',)) if running else ["<p class='muted'>Nothing is being reduced.</p>"]

    out.append("<h2>Queued (%i)</h2>" % len(queued))
    out += _job_table(queued, ('queue',)) if queued else ["<p class='muted'>The queue is empty.</p>"]

    out.append("<h2>Finished in the last %i days (%i)</h2>" % (status['days'], len(finished)))
    out += _job_table(finished, ('node', 'verdict')) if finished else ["<p class='muted'>None.</p>"]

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
            state = 'correlating' if node['correlator'] else 'available'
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

#!/usr/bin/env python3

"""
Report on the status of the pulsar pipeline, optionally posting it to the
OpScreen dashboard where pulsar_monitoring can read it.
"""

import sys
import json
import time
import argparse
from datetime import datetime, timezone

from common import *


OPSCREEN_URL = "https://lwalab.phys.unm.edu/OpScreen/update"

# TODO: OpScreen does not have a pulsar slot yet.  Fill these in once one is
# defined (eLWA_job_manager uses site='elwa', subsystem='SUM').
OPSCREEN_SITE = None
OPSCREEN_SUBSYSTEM = None


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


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
    for row in rows:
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
                     'verdict': VERDICTS.get(row['status'], 'pending')})

    nodes = []
    for hostname in sorted(NODES):
        current = [j['id'] for j in jobs if j['status'] == 'reducing' and j['node'] == hostname]
        nodes.append({'node':       hostname,
                      'correlator': is_correlator_active(hostname),
                      'paused':     is_paused(hostname),
                      'jobs':       current})

    return {'generated': iso(time.time()), 'nodes': nodes, 'jobs': jobs}


def main(args):
    status = collect(args.days)

    if args.json:
        print(json.dumps(status, indent=2))
    elif args.upload:
        if OPSCREEN_SITE is None:
            print("No OpScreen slot is configured for the pulsar pipeline yet (see OPSCREEN_SITE in report.py)")
            sys.exit(1)
        from lwa_auth import KEYS as LWA_AUTH_KEYS
        from lwa_auth.signed_requests import post as signed_post
        uh = signed_post(LWA_AUTH_KEYS.get('lwaucf', kind='private'), OPSCREEN_URL,
                         data={'site': OPSCREEN_SITE, 'subsystem': OPSCREEN_SUBSYSTEM,
                               'data': json.dumps(status)})
        uh.close()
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
    parser.add_argument('-u', '--upload', action='store_true',
                        help='upload the report to OpScreen')
    args = parser.parse_args()
    main(args)

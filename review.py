#!/usr/bin/env python3

"""
Build review pages for reduced observations.

The review answers one question: did the reduction run correctly on the
right data?  For each observation it collects the prepfold timing plots and a
few numbers that are already in the reduction outputs:

  * S/N of the timing, search, and unmasked folds (from the .bestprof files)
  * the fraction of the data flagged by rfifind (from the .mask files)
  * how far the ephemeris has drifted: the search fold's best period and DM
    compared with the timing fold and the catalog DM
  * the source, position, and raw data file named in the DSPSR headers

Pages are written under REVIEW_PATH as static HTML with an index of
everything waiting for review.  Flags only sort and highlight observations;
they are not acceptance criteria.

This can also be run by hand on any reduced directory, including one
downloaded from the archive:

    review.py summarize <dir> --psr B0329+54 --mjd 60703
    review.py index
"""

import os
import re
import sys
import glob
import html
import json
import math
import time
import shutil
import sqlite3
import argparse
import numpy as np
from datetime import datetime, timezone

from common import *


# Highlighting thresholds.  These are for sorting the review, not for
# accepting or rejecting data.
NO_DETECTION_SIGMA = 3.0
HIGH_MASK_FRACTION = 0.4
MAX_POSITION_OFFSET = 60.0      # arcsec between the .hdr and catalog positions


def parse_bestprof(filename):
    """
    Read the header of a prepfold .bestprof file.  Returns a dictionary with
    'sigma', 'redchi2', 'p_topo' (ms), 'p_topo_err' (ms), 'dm', and
    'input_file'.  Missing values are None.
    """

    info = {'sigma': None, 'redchi2': None, 'p_topo': None, 'p_topo_err': None,
            'dm': None, 'input_file': None}
    with open(filename, 'r') as fh:
        for line in fh:
            if not line.startswith('#'):
                break
            key, _, value = line[1:].partition('=')
            if not value:
                key, _, value = line[1:].partition('<')
            key, value = key.strip(), value.strip()
            try:
                if key == 'Input file':
                    info['input_file'] = value
                elif key == 'Reduced chi-sqr':
                    info['redchi2'] = float(value)
                elif key.startswith('Prob(Noise)'):
                    mtch = re.search(r'~\s*([0-9.]+)\s*sigma', value)
                    if mtch is not None:
                        info['sigma'] = float(mtch.group(1))
                elif key == 'Best DM':
                    info['dm'] = float(value)
                elif key == 'P_topo (ms)':
                    fields = value.split()
                    info['p_topo'] = float(fields[0])
                    if len(fields) >= 3:
                        info['p_topo_err'] = float(fields[2])
            except (ValueError, IndexError):
                pass
    return info


def mask_fraction(filename):
    """
    Return the fraction of channel/interval cells zapped in an rfifind .mask
    file.  This follows the file layout used by PRESTO's rfifind.read_mask().
    """

    with open(filename, 'rb') as fh:
        np.fromfile(fh, dtype=np.float64, count=6)
        nchan, nint, ptsperint = np.fromfile(fh, dtype=np.int32, count=3)
        nzap = np.fromfile(fh, dtype=np.int32, count=1)[0]
        zap_chans = set(np.fromfile(fh, dtype=np.int32, count=nzap)) if nzap else set()
        nzap = np.fromfile(fh, dtype=np.int32, count=1)[0]
        zap_ints = set(np.fromfile(fh, dtype=np.int32, count=nzap)) if nzap else set()
        nzap_per_int = np.fromfile(fh, dtype=np.int32, count=nint)
        zapped = 0
        for i, nzap in enumerate(nzap_per_int):
            if nzap == nchan:
                chans = set(range(nchan))
            elif nzap:
                chans = set(np.fromfile(fh, dtype=np.int32, count=nzap))
            else:
                chans = set()
            if i in zap_ints:
                zapped += nchan
            else:
                zapped += len(chans | zap_chans)
    return zapped / float(nchan*nint)


def read_hdr(filename):
    """
    Read a DSPSR header file into a dictionary.
    """

    hdr = {}
    with open(filename, 'r') as fh:
        for line in fh:
            fields = line.split(None, 1)
            if len(fields) == 2:
                hdr[fields[0]] = fields[1].strip()
    return hdr


def _sexagesimal(value, hours=False):
    sign = -1 if value.strip().startswith('-') else 1
    parts = [abs(float(p)) for p in value.strip().lstrip('+-').split(':')]
    while len(parts) < 3:
        parts.append(0.0)
    deg = sign*(parts[0] + parts[1]/60.0 + parts[2]/3600.0)
    return deg*15.0 if hours else deg


def position_offset(ra1, dec1, ra2, dec2):
    """
    Return the approximate separation in arcsec between two sexagesimal
    positions.
    """

    r1, d1 = _sexagesimal(ra1, hours=True), _sexagesimal(dec1)
    r2, d2 = _sexagesimal(ra2, hours=True), _sexagesimal(dec2)
    dra = (r1 - r2)*math.cos(math.radians((d1 + d2)/2.0))
    return math.hypot(dra, d1 - d2)*3600.0


def load_catalog(psr):
    """
    Return the catalog DM, RA, and Dec for a pulsar from LWAPulsarsList.db.
    """

    try:
        conn = sqlite3.connect(PULSARS_DATABASE)
        row = conn.execute("SELECT dm, ra, dec FROM LWAPulsars WHERE name=?", (psr,)).fetchone()
        conn.close()
    except sqlite3.Error:
        row = None
    if row is None:
        return None
    return {'dm': float(row[0]), 'ra': str(row[1]), 'dec': str(row[2])}


def _find(dirname, pattern):
    matches = sorted(glob.glob(os.path.join(dirname, pattern)))
    return matches[0] if matches else None


def summarize(dirname, psr, mjd, raw_files=None):
    """
    Collect the review information for one reduced observation directory.
    """

    catalog = load_catalog(psr)
    summary = {'psr': psr, 'mjd': mjd, 'generated': datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
               'catalog': catalog, 'folds': [], 'headers': [], 'flags': []}
    flags = summary['flags']

    # One entry per tuning plus the combined fold, named from the timing fold
    for timing in sorted(glob.glob(os.path.join(dirname, '*_timing_masked_PSR_*.pfd.bestprof'))):
        prefix = os.path.basename(timing).split('_timing_masked_PSR_')[0]
        name = prefix.replace('drx_%i_%s' % (mjd, psr), '').lstrip('_') or 'combined'
        fold = {'name': name, 'prefix': prefix}

        t = parse_bestprof(timing)
        fold['snr_timing'] = t['sigma']
        fold['redchi2'] = t['redchi2']
        fold['input_file'] = t['input_file']

        unmasked = _find(dirname, prefix + '_timing_unmasked_PSR_*.pfd.bestprof')
        fold['snr_unmasked'] = parse_bestprof(unmasked)['sigma'] if unmasked else None

        search = _find(dirname, prefix + '_search_masked_PSR_*.pfd.bestprof')
        fold['snr_search'] = fold['dp_sigma'] = fold['dm_search'] = fold['ddm'] = None
        if search:
            s = parse_bestprof(search)
            fold['snr_search'] = s['sigma']
            fold['dm_search'] = s['dm']
            if None not in (s['p_topo'], t['p_topo']) and s['p_topo_err']:
                fold['dp_sigma'] = (s['p_topo'] - t['p_topo'])/s['p_topo_err']
            if s['dm'] is not None and catalog is not None:
                fold['ddm'] = s['dm'] - catalog['dm']

        mask = os.path.join(dirname, prefix + '_rfifind.mask')
        try:
            fold['mask_fraction'] = mask_fraction(mask)
        except (OSError, ValueError, IndexError):
            fold['mask_fraction'] = None

        image = _find(dirname, prefix + '_timing_masked_PSR_*.pfd.png')
        fold['image'] = os.path.basename(image) if image else None

        if fold['snr_timing'] is not None and fold['snr_timing'] < NO_DETECTION_SIGMA:
            flags.append("no detection in the %s timing fold (%.1f sigma)" % (name, fold['snr_timing']))
        if fold['mask_fraction'] is not None and fold['mask_fraction'] > HIGH_MASK_FRACTION:
            flags.append("%.0f%% of %s is flagged" % (fold['mask_fraction']*100, name))
        if fold['input_file'] and ('_%i_' % mjd not in fold['input_file'] or psr not in fold['input_file']):
            flags.append("%s was folded from %s" % (name, fold['input_file']))
        summary['folds'].append(fold)

    if not summary['folds']:
        flags.append("no timing folds found")

    # The DSPSR headers say which source and raw file went into each tuning
    raw_bases = None if raw_files is None else set(os.path.basename(f) for f in raw_files if f)
    for hdrfile in sorted(glob.glob(os.path.join(dirname, '%s_*.hdr' % psr))):
        hdr = read_hdr(hdrfile)
        entry = {'file': os.path.basename(hdrfile), 'source': hdr.get('SOURCE'), 'ra': hdr.get('RA'),
                 'dec': hdr.get('DEC'), 'freq': hdr.get('FREQ'), 'datafile': hdr.get('DATAFILE'),
                 'offset': None}
        if entry['source'] != psr:
            flags.append("%s names source %s" % (entry['file'], entry['source']))
        if catalog is not None and entry['ra'] and entry['dec']:
            try:
                entry['offset'] = position_offset(entry['ra'], entry['dec'], catalog['ra'], catalog['dec'])
                if entry['offset'] > MAX_POSITION_OFFSET:
                    flags.append("%s position is %.0f\" from the catalog" % (entry['file'], entry['offset']))
            except ValueError:
                pass
        if raw_bases is not None and entry['datafile']:
            base = entry['datafile'].rsplit('_b', 1)[0]
            if base not in raw_bases:
                flags.append("%s points to %s, not this job's raw data" % (entry['file'], entry['datafile']))
        summary['headers'].append(entry)

    return summary


def page_dir(psr, mjd, job_id=None, root=None):
    root = REVIEW_PATH if root is None else root
    name = str(mjd) if job_id is None else "%i_job%i" % (mjd, job_id)
    return os.path.join(root, psr, name)


def _fmt(value, spec, missing='&ndash;'):
    return missing if value is None else spec % value


_STYLE = """
body { font-family: sans-serif; margin: 1.5em; color: #222; }
table { border-collapse: collapse; margin-bottom: 1.5em; }
th, td { border: 1px solid #ccc; padding: 0.3em 0.6em; text-align: right; }
th { background: #f0f0f0; }
td.l, th.l { text-align: left; }
tr.flagged td { background: #fff3e0; }
.flags { background: #fff3e0; border-left: 4px solid #e65100; padding: 0.5em 1em; margin-bottom: 1.5em; }
.ok { color: #2e7d32; }
.grid { display: flex; flex-wrap: wrap; gap: 1em; }
.grid figure { margin: 0; width: 48%; min-width: 400px; }
.grid img { width: 100%; border: 1px solid #ccc; }
"""


def write_page(summary, dirname, outdir):
    """
    Write the review page for one observation and copy its plots.
    """

    os.makedirs(outdir, exist_ok=True)
    for fold in summary['folds']:
        if fold['image']:
            shutil.copy2(os.path.join(dirname, fold['image']), os.path.join(outdir, fold['image']))

    with open(os.path.join(outdir, 'summary.json'), 'w') as fh:
        json.dump(summary, fh, indent=2)

    e = html.escape
    psr, mjd = summary['psr'], summary['mjd']
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'>",
           "<title>%s MJD %i</title><style>%s</style></head><body>" % (e(psr), mjd, _STYLE),
           "<p><a href='../../index.html'>&larr; all observations</a></p>",
           "<h1>%s &mdash; MJD %i</h1>" % (e(psr), mjd)]
    meta = []
    if summary.get('job_id') is not None:
        meta.append("job %i" % summary['job_id'])
    if summary.get('mode'):
        meta.append(summary['mode'])
    if summary['catalog']:
        meta.append("catalog DM %.4f" % summary['catalog']['dm'])
    meta.append("generated %s" % summary['generated'])
    out.append("<p>%s</p>" % ' &middot; '.join(e(m) for m in meta))

    if summary['flags']:
        out.append("<div class='flags'><b>Look at:</b><ul>%s</ul></div>"
                   % ''.join("<li>%s</li>" % e(f) for f in summary['flags']))
    else:
        out.append("<p class='ok'>Nothing flagged.</p>")

    out.append("<h2>Folds</h2><table><tr><th class='l'>Fold</th><th>Timing S/N</th><th>Unmasked S/N</th>"
               "<th>Search S/N</th><th>Reduced &chi;&sup2;</th><th>Flagged</th>"
               "<th>&Delta;P (search&minus;timing) / &sigma;</th><th>Search DM</th><th>&Delta;DM vs catalog</th></tr>")
    for f in summary['folds']:
        flagged = (f['snr_timing'] is not None and f['snr_timing'] < NO_DETECTION_SIGMA) or \
                  (f['mask_fraction'] is not None and f['mask_fraction'] > HIGH_MASK_FRACTION)
        out.append("<tr%s><td class='l'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td></tr>"
                   % (" class='flagged'" if flagged else '', e(f['name']),
                      _fmt(f['snr_timing'], '%.1f'), _fmt(f['snr_unmasked'], '%.1f'), _fmt(f['snr_search'], '%.1f'),
                      _fmt(f['redchi2'], '%.2f'), _fmt(None if f['mask_fraction'] is None else f['mask_fraction']*100, '%.1f%%'),
                      _fmt(f['dp_sigma'], '%+.1f'), _fmt(f['dm_search'], '%.3f'), _fmt(f['ddm'], '%+.3f')))
    out.append("</table>")

    if summary['headers']:
        out.append("<h2>Inputs</h2><table><tr><th class='l'>Header</th><th class='l'>Source</th><th>RA</th><th>Dec</th>"
                   "<th>Offset from catalog</th><th>Freq (MHz)</th><th class='l'>Raw data</th></tr>")
        for h in summary['headers']:
            out.append("<tr><td class='l'>%s</td><td class='l'>%s</td><td>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='l'>%s</td></tr>"
                       % (e(h['file']), e(str(h['source'])), e(str(h['ra'])), e(str(h['dec'])),
                          _fmt(h['offset'], '%.1f&quot;'), e(str(h['freq'])), e(str(h['datafile']))))
        out.append("</table>")

    out.append("<h2>Timing folds</h2><div class='grid'>")
    for f in summary['folds']:
        if f['image']:
            out.append("<figure><a href='%s'><img src='%s' alt='%s'></a><figcaption>%s</figcaption></figure>"
                       % (e(f['image']), e(f['image']), e(f['name']), e(f['name'])))
    out.append("</div></body></html>")

    with open(os.path.join(outdir, 'index.html'), 'w') as fh:
        fh.write('\n'.join(out))


def write_review(job, jobdir):
    """
    Write the review page for a pipeline job.  Called by archive.py before
    the products are copied to the archive and the job directory is removed.
    """

    summary = summarize(jobdir, job['psr'], job['mjd'], raw_files=[job['file1'], job['file2']])
    summary['job_id'] = job['id']
    summary['mode'] = job['mode']
    write_page(summary, jobdir, page_dir(job['psr'], job['mjd'], job['id']))
    build_index()
    return summary


def load_summary(job):
    """
    Return the review summary for a pipeline job, or None if there isn't one.
    """

    try:
        with open(os.path.join(page_dir(job['psr'], job['mjd'], job['id']), 'summary.json'), 'r') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def remove_review(job):
    """
    Remove the review page for a pipeline job.
    """

    outdir = page_dir(job['psr'], job['mjd'], job['id'])
    shutil.rmtree(outdir, ignore_errors=True)
    try:
        os.rmdir(os.path.dirname(outdir))
    except OSError:
        pass


def build_index(root=None):
    """
    Write the index page listing every observation waiting for review,
    flagged observations first.
    """

    root = REVIEW_PATH if root is None else root
    summaries = []
    for filename in glob.glob(os.path.join(root, '*', '*', 'summary.json')):
        try:
            with open(filename, 'r') as fh:
                s = json.load(fh)
        except (OSError, ValueError):
            continue
        s['_link'] = os.path.relpath(os.path.join(os.path.dirname(filename), 'index.html'), root)
        summaries.append(s)
    summaries.sort(key=lambda s: (len(s['flags']) == 0, s['psr'], s['mjd']))

    e = html.escape
    out = ["<!DOCTYPE html><html><head><meta charset='utf-8'>",
           "<title>Pulsar pipeline review</title><style>%s</style></head><body>" % _STYLE,
           "<h1>Observations waiting for review</h1>",
           "<p>%i observation(s), %i flagged. Updated %s. Flags only sort this list; they are not acceptance criteria.</p>"
           % (len(summaries), sum(1 for s in summaries if s['flags']),
              datetime.now(tz=timezone.utc).strftime('%Y-%m-%d %H:%M UTC')),
           "<table><tr><th class='l'>Pulsar</th><th>MJD</th><th class='l'>Mode</th><th>Timing S/N (min&ndash;max)</th>"
           "<th>Most flagged</th><th>Combined &Delta;P / &sigma;</th><th class='l'>Flags</th></tr>"]
    for s in summaries:
        snrs = [f['snr_timing'] for f in s['folds'] if f['snr_timing'] is not None]
        masks = [f['mask_fraction'] for f in s['folds'] if f['mask_fraction'] is not None]
        combined = [f for f in s['folds'] if f['name'] == 'combined'] or s['folds'][:1]
        dp = combined[0]['dp_sigma'] if combined else None
        out.append("<tr%s><td class='l'><a href='%s'>%s</a></td><td>%i</td><td class='l'>%s</td><td>%s</td><td>%s</td><td>%s</td><td class='l'>%s</td></tr>"
                   % (" class='flagged'" if s['flags'] else '', e(s['_link']), e(s['psr']), s['mjd'], e(s.get('mode') or ''),
                      '%.1f&ndash;%.1f' % (min(snrs), max(snrs)) if snrs else '&ndash;',
                      _fmt(max(masks)*100 if masks else None, '%.1f%%'), _fmt(dp, '%+.1f'),
                      e('; '.join(s['flags']))))
    out.append("</table></body></html>")

    os.makedirs(root, exist_ok=True)
    tmpname = os.path.join(root, '.index.html.tmp')
    with open(tmpname, 'w') as fh:
        fh.write('\n'.join(out))
    os.replace(tmpname, os.path.join(root, 'index.html'))


def main(args):
    root = REVIEW_PATH if args.output is None else args.output
    if args.command == 'summarize':
        summary = summarize(args.dir, args.psr, args.mjd)
        outdir = page_dir(args.psr, args.mjd, root=root)
        write_page(summary, args.dir, outdir)
        build_index(root)
        for f in summary['folds']:
            print("%-9s timing S/N %5s  search S/N %5s  flagged %6s  dP/sig %6s  dDM %7s"
                  % (f['name'], _fmt(f['snr_timing'], '%.1f', '-'), _fmt(f['snr_search'], '%.1f', '-'),
                     _fmt(None if f['mask_fraction'] is None else f['mask_fraction']*100, '%.1f%%', '-'),
                     _fmt(f['dp_sigma'], '%+.1f', '-'), _fmt(f['ddm'], '%+.3f', '-')))
        for flag in summary['flags']:
            print("FLAG: %s" % flag)
        print("Wrote %s" % os.path.join(outdir, 'index.html'))
    else:
        build_index(root)
        print("Wrote %s" % os.path.join(root, 'index.html'))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Build review pages for reduced pulsar observations",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-o', '--output', type=str,
                        help='directory to write pages to instead of REVIEW_PATH')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('summarize', help='build the review page for one reduced directory')
    p.add_argument('dir', type=str, help='reduced observation directory')
    p.add_argument('--psr', type=str, required=True, help='pulsar name')
    p.add_argument('--mjd', type=int, required=True, help='observation MJD')
    sub.add_parser('index', help='rebuild the index page')
    args = parser.parse_args()
    main(args)

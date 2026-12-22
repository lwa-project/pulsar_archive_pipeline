# pulsar_archive_pipeline

[![Paper](https://img.shields.io/badge/arXiv-1410.7422-blue.svg)](https://arxiv.org/pdf/1410.7422.pdf)

Software pipeline that reduces LWA pulsar monitoring observations and uploads the
results to the [LWA Pulsar Archive](https://lda10g.alliance.unm.edu/PulsarArchive/).
For the software environment needed to run it, see the LWA Software Library
[pulsar extension](https://github.com/lwa-project/pulsar).

> **Status (late 2026):** the pipeline has just been reorganized into cron-driven
> stage scripts and ported to Python 3. It has not yet been run on the cluster.
> Meanwhile `main`, which still has the old hand-run scripts, is being run on
> the cluster to produce reference results for checking this branch. See
> [Before First Use](#before-first-use).

## Where This Fits

Getting a pulsar observation into the archive involves three pieces:

| Piece | Repository | What it does |
|-------|------------|--------------|
| Scheduling | [pulsar_monitoring](https://github.com/lwa-project/pulsar_monitoring) | Picks which pulsars are due, writes the SDFs, and submits them (project `LK018`) |
| Reduction | **this repository** | Turns the raw DRX recordings into folded profiles, archives, and search products, then uploads them |
| Cluster sharing | [eLWA_job_manager](https://github.com/lwa-project/eLWA_job_manager) (`pulsar_processing/regulatejob.py`) | Pauses pulsar reduction while the cluster is busy with eLWA correlation |

The layout follows eLWA_job_manager: each stage is a separate script run by
`cron`, and they communicate through a single job table.

## Pipeline Stages

```
  Raw DRX data arrives in /data/network/recent_data/pulsar/LK018/<PSR>/
                          │
               ┌──────────▼──────────┐
               │    discover.py      │  Find new observations, check the raw data
               │  (queued / hold /   │
               │   failed-obs)       │
               └──────────┬──────────┘
                          │
               ┌──────────▼──────────┐
               │     reduce.py       │  On each node: write the Makefile with
               │ (reducing → reduced │  makereducepulsar.py, run make in the
               │   or failed-r)      │  background, re-run it in place if it
               │                     │  fails, record how it ended
               └──────────┬──────────┘
                          │
               ┌──────────▼──────────┐
               │     archive.py      │  On each node: check outputs, build the
               │ (completed, or      │  review page, remove large intermediates,
               │  failed-v/failed-a) │  rsync to lda10g
               └──────────┬──────────┘
                          │
               ┌──────────▼──────────┐
               │      clean.py       │  On one node: queue the raw data of
               │ (cleaned/discarded) │  acknowledged jobs archived over a day
               │                     │  ago for deletion; failures wait too
               └─────────────────────┘

  report.py runs independently and writes the status page every 15 minutes.
```

### Raw data cleanup

Raw data that hasn't been cleaned up fills the disk. `reduce.py` won't start a
job that doesn't fit, and pulsar_monitoring schedules fewer observations when
`recent_data` is low on space. The pipeline is a continuous process, so a
backlog slows everything down.

Everything that reduces is uploaded; the review comes afterwards. What the
review gates is the deletion of the raw data: `clean.py` only deletes the raw
data of an observation that is in the archive and whose reduction someone
has acknowledged with `review.py ack` (see [Review Pages](#review-pages)).
Until then the raw data are kept, so a reduction that isn't right can be run
again. Raw data of jobs that failed or are on hold are never deleted
automatically either: they wait for someone to fix and requeue the job, or to
delete them by hand.

`clean.py --auto` runs from cron. It queues the raw data of acknowledged
observations that have been in the archive for at least `RAW_RETENTION`
(one day) for deletion. `clean.py --yes` does the same by hand without the
wait.

## Review Pages

The review checks one thing: that each reduction ran correctly on the right
data. There are no acceptance criteria for the archive. Before uploading,
`archive.py` uses `review.py` to write a page for each observation under
`REVIEW_PATH` (`/home/pulsar/public_html/review/`). It also keeps an index of
everything waiting for review, with flagged observations first. Each page shows:

- the prepfold timing-fold plot for every tuning and for the combined data (is the pulsar there?),
- S/N of the timing, unmasked, and search folds (from the `.bestprof` files),
- the fraction of the data flagged by rfifind (from the `.mask` files),
- ephemeris drift: the search fold's best period minus the timing fold's,
  in units of its uncertainty, and the search DM minus the catalog DM,
- the source, position, and raw data file named in each DSPSR `.hdr` file.
- archive history from the archive's Datasette index (`ARCHIVE_INDEX`): the full-band
  timing fold's significance and the search DM over all earlier epochs, with this epoch
  marked, and a collapsed per-band table. If the index can't be reached, the page says so
  and is written without it.

Flags (no detection below 3σ, more than 40% flagged, wrong source or raw
file, position more than 60" from the catalog) only sort and highlight. They
aren't rules. The search-fold period uncertainties appear to be
underestimated, so treat ΔP as something to watch over time, not a test.

The pages are static HTML under `WEB_PATH` (`~pulsar/public_html`), served
by the web server on the head node along with the
[status page](#status-page). Use SSH port forwarding to view them in a local
browser, for example:

```
ssh -L 8080:localhost:80 <head node>
# then open http://localhost:8080/~pulsar/ (status) or .../~pulsar/review/
```

### Acknowledging a reduction

Each page starts with a box saying whether the reduction has been
acknowledged. Acknowledging it says that someone has looked at the result
(the page, and if needed how it compares with earlier epochs in the archive
and what the searches found) and is happy for the raw data to go. It isn't a
verdict on the data: a non-detection that is understood can be acknowledged.

```
python3 review.py ack 12 --by <your name> --note "non-detection, consistent with earlier epochs"
python3 review.py unack 12        # take it back
```

Run these as `pulsar` on any node. `ack` records the time, who did it and
the note in the job database, and updates the page, the index and the status
page. Give your name with `--by`; without it the acknowledgement is recorded
as done by `pulsar`. Only `reduced` or `completed` jobs can be acknowledged.

If the reduction isn't right, reduce it again with
`update_status.py queued <id>`. That clears any acknowledgement, and the old
page says the job was re-queued until the new reduction replaces it.

`clean.py` lists which observations are acknowledged and which aren't, and
removes an observation's review page when it deletes the raw data.

## Status Page

`report.py --web` writes `index.html` and `status.json` to `WEB_PATH`, so
`http://<head node>/~pulsar/` shows the state of the pipeline:

- each node: up or correlating, whether reduction is paused, and the
  job it is reducing,
- jobs that need attention (failed or on hold), with the reason,
- jobs being reduced, with a rough progress bar, when each started, and when
  its node last checked that `make` was still running (bold if that was over
  an hour ago). Once `make` has finished a job shows as `reduced`, and as
  `archiving` while `archive.py` is working on it,
- the queue in the order `reduce.py` will take it,
- observations still arriving: raw data that `discover.py` is waiting on
  because a file changed in the last `MIN_FILE_AGE` or isn't readable yet.
  How much has been copied is estimated from the session metadata tarballs
  (`LK018_*.tgz`) that come with the data: the SDF's duration, bandwidth and
  beam type (`HIGH_DR` doubles the size) give the expected file size.
  Observations that have finished copying stay on the list until
  `discover.py` queues them at its next hourly run,
- jobs that finished in the last 30 days, with a link to each job's review
  page and whether its reduction has been acknowledged.

The progress bar is the fraction of the final products named by the
Makefile's `all` target (folds, archives, masks, time series, ...) that exist
and have stopped changing. It counts files, not work: the first stage
(`drx2drxi.py` and `writePsrfits2D*.py`) takes hours but makes few products,
so a job sits near 0% for a while and then moves faster. Job directories are on
each node's local disk, so every node runs `report.py --progress` to measure
its own jobs and writes the counts, the start time, and whether `make` is
still running (or how it exited) to `database/progress-<host>.json`.

Cron rewrites it every 15 minutes, and the page reloads itself in the browser.
If it hasn't been rewritten for an hour, it says so at the top. Everything is
written locally: nothing is posted to another server, and no keys are needed.
`status.json` has the same information as `report.py --json`, for
pulsar_monitoring or anything else that wants to read it.

`review.py` also works on any reduced directory, including one downloaded
from the archive, which is handy for learning what normal looks like:

```
python3 review.py -o /tmp/review summarize <dir> --psr B0329+54 --mjd 60703
```

## Cron Schedule

Suggested crontab for the `pulsar` user. `reduce.py` and `archive.py` go on
**every** processing node, and the rest on **one** node:

```crontab
# every processing node (lwaucf1, 2, 3)
10 * * * * python3 /home/pulsar/bin/reduce.py  >> /home/pulsar/logs/reduce-$(hostname).out 2>&1
40 * * * * python3 /home/pulsar/bin/archive.py >> /home/pulsar/logs/archive-$(hostname).out 2>&1
*/15 * * * * python3 /home/pulsar/bin/report.py --progress >> /home/pulsar/logs/report-$(hostname).out 2>&1

# one node only
0  * * * * python3 /home/pulsar/bin/discover.py >> /home/pulsar/logs/discover.out 2>&1
30 * * * * python3 /home/pulsar/bin/clean.py --auto >> /home/pulsar/logs/clean.out 2>&1
2-59/15 * * * * python3 /home/pulsar/bin/report.py --web >> /home/pulsar/logs/report.out 2>&1
```

Everything except the status page runs once an hour. A reduction takes about
10 hours, so checking more often gains little. The offsets let `reduce.py`
pick up jobs that `discover.py` has just queued, and give `archive.py` the rest
of the hour after a reduction finishes. The status page is rewritten every 15
minutes, two minutes after each node has measured its progress.

`regulatejob.py` keeps its own entry, as documented in eLWA_job_manager.

On the nodes, PRESTO is only on `PATH` in interactive login shells, and cron's
default `PATH` also leaves out `/usr/local/bin`. `reduce.py` therefore adds
the settings in `REDUCTION_ENV`, `REDUCTION_PATH` and
`REDUCTION_LD_LIBRARY_PATH` (`common.py`) when it starts `make`. Anything else
that runs the reduction tools outside a login shell needs the same settings.

`/home/pulsar/bin` is a git checkout, shared by all the nodes. Deploy with
`git pull --ff-only` there. Don't commit in it: it can't push to GitHub, so
commits made there stay on the cluster.

Every cron script exits right away if another copy of itself is already
running, so overlapping runs are safe. They also work fine when run by hand.

Several nodes, and people running `update_status.py`, change the job database
at the same time. Every change to a job, together with the check of the job's
state that it depends on, is made while holding an explicit lock: `job_lock()`
in `common.py`, a POSIX lock on `database/pipeline.lock`. The NFS lock manager
enforces it across the nodes. A status change is only made if the job still
has the status it was read with. For example, two nodes can't both claim the
same queued job, and a status set by hand isn't overwritten by a cron script
that read the job earlier.

## Day-to-Day Operation

```
python3 report.py                 # what's running, queued, failed, and what it means
python3 clean.py                  # review problems + list raw data ready for deletion
python3 clean.py --yes            # ...and queue that raw data for deletion now
python3 update_status.py queued 42 -r "fixed the par file"   # requeue job 42
```

When a job fails, start with the [status page](#status-page) or `report.py`,
which give the reason. Then look in the job's working directory on the node
it ran on (see [Working Directory Layout](#working-directory-layout)).

| Status | Meaning | Usual fix |
|--------|---------|-----------|
| `hold` | Configuration is missing (pulsar not in `LWAPulsarsList.db`, no `.par` or `.hdr`), or set aside by hand. A held job that still has processes running in its directory (being finished by hand) keeps its node busy, so `reduce.py` doesn't start another job there | Add the missing configuration, then `update_status.py queued <id>` |
| `failed-obs` | The raw data is unusable (beam files empty or very different in size) | Nothing to reduce. pulsar_monitoring should re-observe. Delete the raw data with `clean.py --include-failed-obs` once someone has looked |
| `failed-r` | `make` failed, and still failed after `MAX_RETRIES` re-runs. The reason names the failed target | Read that step's `*.out` and the `reducepulsar.out.<n>` of each run, fix the problem, remove the job directory, then `update_status.py queued <id>` |
| `failed-v` | Outputs are missing or the directory is too big | Inspect the directory. Requeue, or fix and `update_status.py reduced <id>` |
| `failed-a` | `rsync` to the archive failed (see `archive.err`) | Once the archive is reachable, `update_status.py reduced <id>` |

A reduction that seems stuck may just be paused for correlation.
`report.py` shows this per node, and the paused PIDs are listed in
`/home/pulsar/<host>_pausedpids`.

## Feedback to pulsar_monitoring

Each job in `report.py --json` (and in `status.json` on the status page)
carries a `verdict` that pulsar_monitoring can act on without knowing the details of
this pipeline:

| Verdict | Statuses | Meaning for scheduling |
|---------|----------|------------------------|
| `ok` | `completed`, `cleaned` | The observation is in the archive |
| `pending` | `queued`, `reducing`, `reduced`, `hold` | Not decided yet |
| `requeue` | `failed-obs`, `discarded` | The observation needs to be repeated |
| `rereduce` | `failed-r`, `failed-v`, `failed-a` | The data is fine; the problem is on the reduction side, so don't re-observe |

pulsar_monitoring doesn't read these yet. Today it advances a pulsar's "last
observed" date when the observation is *scheduled*, so a failed observation
waits a full cadence period before it's tried again. An observation that never
produced any data won't appear here at all. The scheduler will have to treat
"scheduled, but no job after a grace period" as a failure too.

## Script Details

### discover.py

Scans `DATA_PATH/[BJ]*` for raw files named `06<MJD>_<id>`. The two beams of an
observation are files with consecutive `<id>` values. Files that are queued for
deletion, unreadable, or modified in the last 30 minutes (still being written)
are skipped. Each new observation is added as:

- `queued`/`combined`: two beam files of about the same size,
- `queued`/`single`: only one beam file, or one of the two is empty (the reason says which),
- `failed-obs`: the beam files differ by more than 0.24% in size, or are all empty,
- `hold`: the pulsar is missing from `LWAPulsarsList.db`, `tzpar/`, or `tzpar/hdr/`.

Pulsars listed in `database/PulsarProcessing.skip` are ignored.

### reduce.py

Runs on each node in `NODES` (`common.py`).

1. Checks the job running on this node. If `make` has finished, it reads
   `make.status`: `0` means `reduced`. Anything else, or a `make` that has
   disappeared without writing a status (e.g. the node was restarted), is a
   failure, with the failed target taken from `reducepulsar.out`.
2. Re-runs a failed `make` in the same directory, up to `MAX_RETRIES` (3) times.
   Make reuses every product that finished, so only the failed and unfinished
   steps run again. The failed run's output is kept as `reducepulsar.out.<n>`,
   and while a retry runs the job stays `reducing`, with the reason saying which
   retry it's on. After the last retry fails, the job is marked `failed-r`.
   - No retry starts while the node is correlating, or with `--no-start`. The
     job waits, still holding the node, and is retried on a later run.
   - If `make` disappeared but processes are still running in the job
     directory, the job is marked `failed-r` without a retry, so two copies of
     the reduction never run side by side.
3. If the node is idle and not claimed for eLWA correlation, it takes the oldest
   queued job that fits on disk. `J0034-0534` and `J0459-0210` only run on
   `lwaucf1`–`3`. It then writes `Make_<PSR>.psr` with `makereducepulsar.py` and
   starts `make` detached from cron, with the reduction tools added to its
   environment (see [Cron Schedule](#cron-schedule)).

A newly started job won't reuse an existing job directory. If a requeued job
finds one, the job fails and asks for the directory to be checked and removed
first.

### makereducepulsar.py

`makereducepulsar.py <PSR> <combine 0|1> <drxfile> [<drxfile2>]`

Prints a Makefile to stdout. It reads the pulsar's processing settings from
`database/LWAPulsarsList.db`, the timing model from `tzpar/<PSR>.par`, and the
DSPSR header template from `tzpar/hdr/<PSR>.hdr`. The default target builds, in
order:

| Target | Tools | Product per tuning (`drx_<MJD>_<PSR>_b<beam>t{1,2}…`) |
|--------|-------|------|
| `fits` | `drx2drxi.py`, `writePsrfits2D[Multi].py` | `_0001.fits` search-mode PSRFITS (deleted before upload) |
| `masks` / `weights` | `create_ignore_chan.py`, `rfifind`, PRESTO `rfifind.py` | `_rfifind.mask`, `_rfifind.weights`, `.ignorechan` |
| `pfds` | `prepfold` | `_{timing,search}_{masked,unmasked}_PSR_<name>.pfd` |
| `subs` | `psrfits_subband` | `_subs_0001.fits` |
| `dats` | `prepdata` | `_DM<dm>_topo_{masked,unmasked}.dat`, `_DM0.00_topo_{masked,unmasked}.dat` |
| `ar` | `dspsr`, plus `psrsh median_6.psh`, `pam`, `psradd` for single-pulse archives | `<MJD>_<PSR>_<freq>MHz.ar` (and `…_SP.ar`) |
| `singlepulse` | `prepsubband`, `single_pulse_search.py`, `crab_search.py`, `crab_plot.py` | `_singlepulse.{ps,tgz}`, `_scatteredsearch.ps`, `_scattersearch.tgz` |
| `station_metadata.txt` | `create_station_metadata.py` | One file per observation, not per tuning: the station metadata bundle (`<project>_<session>.tgz`) for each raw file |

When combining two beams, `combine_lwa2` merges all four tunings into
`drx_<MJD>_<PSR>_0001.fits`, which gets its own mask, subband file, four `.pfd`
files and four `.dat` files.

Many rules retry with different settings when a step fails. For example,
`prepfold` is re-run with larger `-nsub` values.

The Makefile sets `.DELETE_ON_ERROR`, so when a recipe fails, make deletes
the file it was making. A partial output then can't pass for a finished one
when make is run again. Some commands run with `-`, so make ignores their exit
status. For `drx2drxi.py`, the PSRFITS writer and `prepdata`, a checker on the
next line decides instead whether the step worked. Make never deletes
directories, so the single-pulse and scattered-pulse searches build each of
theirs under a `.tmp` name and rename it only once it's complete.

Each `dspsr` run first asks [dspsr_minram.py](dspsr_minram.py) how much memory
it needs. The script runs the same `dspsr` command on the CPU with a 1 MB limit,
which stops during setup after a few seconds and reports the minimum, and works
out the GPU minimum from the same output. The archive is then made with
`-minram` set to twice the minimum, capped at 16 GB but never below the
minimum, on GPU 1, then GPU 0, then the CPU. If the GPU minimum is over 16 GB,
the archive goes straight to the CPU. If the probe fails, the older fixed chain
is used: GPU 2 → 1 → 0 → CPU with `-minram=6144`, then CPU with
`-minram=13312`.

The combined-band `prepdata` holds the whole dispersion sweep across the band
in memory, about 3 GB per unit of DM. When that estimate is more than half of
the node's memory, the Makefile gives the two combined DM `.dat` targets
order-only prerequisites on every `dspsr` archive and the single-tuning DM
`prepdata` runs, so it starts only once those are done and doesn't overlap
them. On lwaucf1 and lwaucf2 that applies above DM ~31, and on lwaucf3 above
DM ~62. Lower-DM pulsars get the same Makefile as before. Every `dspsr`,
`prepdata` and `prepsubband` run is wrapped in `/usr/bin/time`, which appends
its peak memory, run time and command to `peak_memory.log`.

The PSRFITS writer runs with `OMP_NUM_THREADS=8`. With the December 2026
pulsar extension it keeps up with its reader at 8 threads, so the limit costs
almost no time. It halves the writer's CPU use and keeps the load under make's
`-l14`, so other steps can start alongside it.

### archive.py

Runs on each node and handles the `reduced` jobs on that node.

1. Checks the output counts:

   | | `.ar` | `_subs_*.fits` | `.pfd` |
   |---|---|---|---|
   | Single beam | 2 or 4 | 2 | 8 |
   | Combined | 4 or 8 | 5 | 20 |

2. Deletes the large search-mode FITS files. A directory still over 110 GB is
   marked `failed-v`.
3. Writes the [review page](#review-pages). A problem here is reported but
   doesn't stop archiving.
4. `rsync`s `<MJD>/` to `lda10g.alliance.unm.edu:/FileStore/PulsarArchive/<PSR>/`.
5. Removes the local job directory and marks the job `completed`. The raw data
   stays until its reduction is acknowledged and `clean.py` deletes it.

The job stays `reduced` until the copy has finished. The status page shows
it as `archiving` while `archive.py` is running.

### clean.py

Prints:
- everything that needs attention (failures, held jobs, reductions running
  more than two days),
- a status summary,
- the raw data that could be deleted, after checking over SSH that each
  `completed` job really is in the archive, and that its reduction has been
  acknowledged (`review.py ack`). Jobs that aren't acknowledged are listed
  but never deleted, even when named with `--job`.

Nothing is deleted without `--yes` or `--auto`. With `--yes`, it queues those
files with `rmrd -f` and marks the jobs `cleaned`. `--auto` (for cron) does the
same without asking, but only for jobs that have been `completed` for at least
`RAW_RETENTION`. `--include-failed-obs` also deletes the
raw data of failed observations and marks them `discarded`, which still means
"re-observe" to the scheduler. `--job` limits it to particular jobs.

### report.py

Shows the state of each node (correlating, paused, current job) and of every
job that is still in progress, failed, or changed in the last 30 days.
`--json` prints the same information as JSON. `--web` writes it as the
[status page](#status-page) (`index.html` and `status.json` in `WEB_PATH`);
`-o` writes those somewhere else instead, for testing. `--progress` measures
the progress of the jobs reducing on this node, and notes which reduced jobs
`archive.py` is working on, for the status page (see
[Status Page](#status-page)).

### Utility scripts

| Script | Purpose |
|--------|---------|
| `init_database.py` | Create the job database (`database/pipeline.db`) |
| `update_status.py <status> <id>…` | Change job status by hand: `queued` (reduce again, clearing any acknowledgement), `reduced` (retry archiving), `hold`, `failed-obs`, `completed` |
| `review.py ack <id>… [--by …] [--note …]` | Acknowledge that a job's reduction has been checked, so `clean.py` can delete its raw data. `review.py unack` takes it back |

### Helpers called from the Makefile

| Script | Purpose |
|--------|---------|
| `check_drx2drxi_result.py` | Fails the step if `drx2drxi.py` processed less than 99% of the data |
| `check_writepsrfits_result.py` | Fails the step if `writePsrfits2D` processed less than 99% of the data, or if its log has no progress bar at all (a run that died before its first update) |
| `check_prepdata_result.py` | Fails the step if a `prepdata` time series (`.dat`) isn't the length its `.inf` gives (a run that died partway) |
| `create_ignore_chan.py` | Builds the list of channels for `rfifind`, `prepfold` and `prepsubband` to ignore (band edges, known RFI). Calls PRESTO's `readfile` |
| `get_mask_percentage.py` | Fails if the rfifind mask zaps more than 40% of channels or intervals; the single-pulse search then runs without the mask |
| `median_6.psh` | `psrsh` median-zap script for single-pulse archives |
| `single_pulse_search.py` | Local copy of PRESTO's single-pulse search |
| `crab_search.py`, `crab_plot.py` | Scattered (giant) pulse search and plotting |
| `create_station_metadata.py` | Writes `station_metadata.txt`, which names the station metadata bundle for each raw file. It matches each bundle by the raw file name in the bundle's `_metadata.txt`, and writes `not_found` instead of failing when there's no match. `--backfill` writes the same file for every MJD that still has bundles next to the raw data. Session numbers are sometimes reused, so the raw file name is the reliable key |

## Working Directory Layout

```
<workdir>/                          # NODES[<host>]['workdir'] in common.py
└── <PSR>/
    └── <MJD>/
        ├── Make_<PSR>.psr          # generated Makefile
        ├── makefile.err            # errors from makereducepulsar.py
        ├── make.pid                # PID of the background make
        ├── make.status             # make's exit status, written when it finishes
        ├── reducepulsar.out        # make output: start here when debugging
        ├── reducepulsar.out.<n>    # output of earlier runs that failed and were retried
        ├── singlebeam              # present only for single-beam runs
        ├── drx2drxi_<n>.out
        ├── writepsrfits.out
        ├── *_rfifind.out
        ├── *_{timing,search}_{masked,unmasked}.out   # prepfold
        ├── *_subs.out              # psrfits_subband
        ├── dspsr_<freq>MHz.out
        ├── peak_memory.log         # peak memory and run time of each dspsr, prepdata and prepsubband run
        ├── archive.log / .err      # rsync output
        └── …products listed above…
```

## Databases

### database/pipeline.db: job tracking

Created with `init_database.py`. It lives on the shared `/home` and isn't in
git. Table `jobs`:

| Column | Description |
|--------|-------------|
| `id` | Job ID used by `report.py`, `clean.py` and `update_status.py` |
| `psr`, `mjd` | Pulsar and observation MJD |
| `file1`, `file2` | Raw files. For single-beam jobs `file1` is the one reduced, and `file2` (if any) is the empty partner |
| `mode` | `combined` or `single` |
| `node`, `workdir` | Where the job was reduced |
| `status`, `reason` | Current status and why |
| `size` | Size of the job directory in bytes (updated while it runs) |
| `attempts` | How many times `make` has been started for the job (1 + retries). Reset by `update_status.py queued`. Older databases get this column automatically |
| `created`, `updated` | Unix times: when the job was added and when its status last changed |

### database/LWAPulsarsList.db: per-pulsar processing settings

One row per pulsar in table `LWAPulsars`.

| Column | Used for |
|--------|----------|
| `name` | Pulsar name; must match the data directory, `tzpar/<name>.par`, and `tzpar/hdr/<name>.hdr` |
| `dm` | Dispersion measure for `writePsrfits2D`, `prepfold`, `prepdata`, `psrfits_subband` |
| `ra`, `dec` | Position written into the PSRFITS header |
| `writepsrnchan` | `writePsrfits2D --nchan` |
| `writepsrnsblk` | `writePsrfits2D --nsblk` |
| `ntbin` | `prepfold -n` for timing folds |
| `nsbin` | `prepfold -n` for search folds |
| `nsub` | Not currently used (`-nsub` is fixed at 128 in `makereducepulsar.py`) |
| `dspsrbins` | `dspsr -b` |
| `dspsrchans` | `dspsr -F <n>:D` (single-pulse archives always use 1024) |
| `dspsrT` | `dspsr -L` sub-integration length (s) |
| `subbanddstime` | `psrfits_subband -dstime` |
| `dosinglepulse` | `1` = also make single-pulse `dspsr` archives (`_SP.ar`) |
| `searchsinglepulse` | `1` = run the single-pulse search |
| `searchscatteredpulse` | `1` = run the scattered-pulse search |

### database/PulsarProcessing.skip

Pulsar names, one per line, that `discover.py` ignores.

## Adding a Pulsar

1. In `pulsar_monitoring`, run `addPulsar.py`, then create
   `/data/network/recent_data/pulsar/LK018/<PSR>` on the UCF.
2. Here, add:
   - a row to `LWAPulsarsList.db` (copying a similar pulsar's settings is a good
     starting point),
   - `tzpar/<PSR>.par`, a timing model whose `PSR` line gives the name used in
     `.pfd` filenames,
   - `tzpar/hdr/<PSR>.hdr`, a DSPSR header template (see
     `tzpar/hdr/J1005+3015.hdr`). The Makefile appends `FREQ` and `DATAFILE`.

Observations of a pulsar that's missing any of these go to `hold`. Once the
configuration is in place, requeue them with `update_status.py queued <id>`.

## Configuration

Everything is set in `common.py`:

| Name | Meaning |
|------|---------|
| `DATA_PATH` | Where raw observations arrive (`/data/network/recent_data/pulsar/LK018`) |
| `DATABASE`, `PULSARS_DATABASE`, `SKIP_FILE` | Job database, pulsar settings, skip list (all in `database/`) |
| `TZPAR_PATH` | Timing models and DSPSR headers |
| `RDQ_PATH` | Pending `rmrd` deletions |
| `PAUSED_PIDS_PATH`, `CORRELATOR_FLAG_PATHS` | Files used by `regulatejob.py` for cluster sharing |
| `ARCHIVE_HOST`, `ARCHIVE_PATH` | Where products are archived |
| `ARCHIVE_INDEX` | The archive's Datasette index (read only), used for the archive history on the review pages |
| `WEB_PATH`, `REVIEW_PATH` | Where the status page and the review pages are written (served as `~pulsar/`) |
| `NODES` | Processing nodes, their working directories, and `make -j`/`-l` settings |
| `REDUCTION_ENV`, `REDUCTION_PATH`, `REDUCTION_LD_LIBRARY_PATH` | Environment added for `make`, so it finds PRESTO, DSPSR and the rest when run from cron |
| `LARGE_DM`, `LARGE_NODES` | Combined-mode observations of pulsars above this DM are only reduced on these nodes, because the combined-band `prepdata` needs about 3 GB of memory per unit of DM |
| `COMBINED_PREPDATA_GB_PER_DM`, `COMBINED_PREPDATA_MEM_FRACTION` | The combined-band `prepdata` memory estimate (3.04 GB per unit of DM), and the fraction of a node's memory above which it waits for `dspsr` and the single-tuning `prepdata` runs (0.5) |
| `MAX_SIZE_DIFF`, `MAX_JOB_SIZE`, `MIN_FILE_AGE` | Thresholds described above |
| `RAW_RETENTION` | How long `clean.py --auto` keeps raw data after an observation is archived (one day) |
| `MAX_RETRIES` | How many times `reduce.py` re-runs a failed `make` before marking the job `failed-r` (3) |

Other paths are hard-coded in the scripts themselves:
- `/usr/local/extensions/Pulsar/` holds `drx2drxi.py`, `writePsrfits2D.py` and
  `writePsrfits2DMulti.py` (from the pulsar extension).
- `/usr/local/presto/` holds the PRESTO tools.

## Dependencies

- Python 3 with [LSL](https://github.com/lwa-project/lsl), NumPy, SciPy, matplotlib, `psutil`
- The LSL [pulsar extension](https://github.com/lwa-project/pulsar): `drx2drxi.py`, `writePsrfits2D*.py`, `combine_lwa2`
- [PRESTO](https://github.com/scottransom/presto) with its Python 3 package: `rfifind`, `prepfold`, `prepdata`, `prepsubband`, `readfile`
- [DSPSR](https://dspsr.sourceforge.net/) (with CUDA) and [PSRCHIVE](https://psrchive.sourceforge.net/): `dspsr`, `psrsh`, `pam`, `psradd`
- [psrfits_utils](https://github.com/scottransom/psrfits_utils): `psrfits_subband`
- `rsync`, `ssh` (access to the archive host), `rmrd`

## Known Issues

- **Archives from late 2024 to December 2026 were made on the CPU.** Each
  archive was tried on GPU 2, GPU 1, GPU 0, then the CPU, and every GPU
  attempt failed:
  - lwaucf1–3 only have GPUs 0 and 1, so `-cuda 2` always failed
    (`device=2 >= ndevice=2`).
  - The `-cuda 1` command was malformed until December 2026.
  - `-cuda` runs crashed with `std::bad_alloc` because the installed dspsr had
    stale CUDA objects (lwa-project/pulsar#22). A clean rebuild fixed this.

  The 35.1 MHz band also needs more than the old fixed 6144 MB on the GPU, so it
  always fell back to the CPU. The memory probe described under
  [makereducepulsar.py](#makereducepulsarpy) replaced the fixed limits in
  December 2026.
- **`dspsr_<freq>MHz.out` files are empty.** Only dspsr's standard output goes
  there. Its messages, including errors, go to standard error and end up in
  `reducepulsar.out`.

## Before First Use

- [x] Set the working directory for lwaucf1-3 in `NODES` (`/data/local/pulsar`).
- [x] Run `init_database.py` and set up the crontab above.
- [ ] Check the Python 3 port by re-reducing an observation that's already in
      the archive and comparing products.
- [x] Check that PRESTO reads `.ignorechan` files as expected. It didn't:
      see [Changes From the Old Pipeline](#changes-from-the-old-pipeline).
- [x] Serve `~pulsar/public_html` from the head node's web server (Apache
      `mod_userdir`, and `/home/pulsar` readable by the server).

## Changes From the Old Pipeline

The old scripts (`startpulsarprocess.py`, `check_and_upload_results.py`,
`remove_completed_files*.py`, `remove_from_processing_db.py`,
`add_pulsar_to_db.py`, `psr_directory_size.py`) are in git history before
the `py3-cron-pipeline` branch, and were run by hand.
Behavior changes worth knowing:

- **The channel masks are now applied.** `create_ignore_chan.py` wrote the
  channel count on the first line of every `.ignorechan` file, and PRESTO reads
  only the first line, so the band edges and RFI ranges were never ignored.
- **Single-pulse searches now use the RFI mask.** `get_mask_percentage.py` had
  a typo that made it always fail, so the old pipeline always searched
  *unmasked* data.
- A malformed `dspsr` fallback command (GPU 1, tuning 1) was fixed.
- `check_writepsrfits_result.py` works under Python 3. Before, it failed every
  multi-beam reduction.
- Single-pulse archives use 1024 channels (see the table below).
- Observations with mismatched beam files are now recorded as `failed-obs`.
  The old pipeline skipped them silently, and their raw data sat on disk
  indefinitely.

### Effect on archived results

Results in the archive from before December 2026 were made with the old
behavior:

| Period | What happened | Products affected |
|--------|---------------|-------------------|
| March 2021 – December 2026 | `.ignorechan` files started with the channel count, so PRESTO ignored only the last channel instead of the band edges and RFI ranges. | Everything built with `-ignorechan`: rfifind masks and weights, `prepfold` `.pfd` files, `prepsubband` single-pulse and scattered-pulse searches |
| At least July 2020 – December 2026 | `get_mask_percentage.py` always failed, so single-pulse searches never used the rfifind mask. | Single-pulse search products (`_singlepulse.{ps,tgz}`) |
| October 2024 – December 2026 | A Python 3 change turned the single-pulse channel test into a real comparison, so pulsars with `dspsrchans` below 1024 (512 for 21 pulsars) got 512-channel `_SP.ar` files. Before and after this period they get 1024. | `…_SP.ar` single-pulse archives |
| August 2024 – December 2026 | The dspsr build installed in August 2024 (411c16da) wrote the par file's DM into the archive's RM: `get_rotation_measure()` read `DM` instead of `RM`. Only the header is wrong; the data were not Faraday-rotated (`RM_CORR` = 0). lwaucf2 ran an older dspsr until December 2026, and its archives have RM = 0. Fixed with a one-line patch in December 2026 (lwa-project/pulsar#22). | RM in the SUBINT header and HISTORY of `.ar` and `_SP.ar` files |

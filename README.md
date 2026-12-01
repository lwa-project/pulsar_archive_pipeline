# pulsar_archive_pipeline

[![Paper](https://img.shields.io/badge/arXiv-1410.7422-blue.svg)](https://arxiv.org/pdf/1410.7422.pdf)

Software pipeline that reduces LWA pulsar monitoring observations and uploads the
results to the [LWA Pulsar Archive](https://lda10g.alliance.unm.edu/PulsarArchive/).
For the software environment needed to run it, see the LWA Software Library
[pulsar extension](https://github.com/lwa-project/pulsar).

> **Status (late 2026):** the pipeline is not running right now. Several scripts
> still need Python 2 and there are known bugs (see [Known Issues](#known-issues)).
> This README describes how the pipeline worked when it last ran. It was
> reconstructed from the code, so treat anything marked *(inferred)* as a best
> guess and correct it when you learn otherwise.

## Where This Fits

Getting a pulsar observation into the archive involves three pieces:

| Piece | Repository | What it does |
|-------|------------|--------------|
| Scheduling | [pulsar_monitoring](https://github.com/lwa-project/pulsar_monitoring) | Picks which pulsars are due, writes the SDFs, and submits them (project `LK018`) |
| Reduction | **this repository** | Turns the raw DRX recordings into folded profiles, archives, and search products, then uploads them |
| Cluster sharing | [eLWA_job_manager](https://github.com/lwa-project/eLWA_job_manager) (`pulsar_processing/regulatejob.py`) | Pauses pulsar reduction while the cluster is busy with eLWA correlation |

Nothing reports back from reduction to scheduling yet. `pulsar_monitoring`
advances a pulsar's "last observed" date when the observation is *scheduled*,
so an observation that fails is not retried until the pulsar's next regular
cadence comes around.

## Pipeline Overview

```
  Raw DRX data arrives in /data/network/recent_data/pulsar/LK018/<PSR>/
                          │
               ┌──────────▼───────────────┐
               │  startpulsarprocess.py   │  Pick the oldest eligible observation,
               │ (status: processing)     │  record it in PulsarProcessing.db,
               └──────────┬───────────────┘  create <PSR>/<MJD>/
                          │
               ┌──────────▼───────────────┐
               │  makereducepulsar.py     │  Write a Makefile (Make_<PSR>.psr)
               └──────────┬───────────────┘  tailored to this pulsar
                          │
               ┌──────────▼───────────────┐
               │  make -j (background)    │  drx2drxi → PSRFITS → rfifind → prepfold
               │                          │  → psrfits_subband → prepdata → dspsr
               └──────────┬───────────────┘  (→ single-pulse searches)
                          │
               ┌──────────▼────────────────────┐
               │ check_and_upload_results.py   │  Check outputs, delete large intermediates,
               │ (status: copied / waiting)    │  rsync to lda10g, optionally start next job
               └──────────┬────────────────────┘
                          │
               ┌──────────▼───────────────┐
               │ remove_completed_files2  │  Queue the raw data for deletion
               │ (status: scheduled)      │  with rmrd. This cannot be undone.
               └──────────────────────────┘
```

## How It Was Operated

Apart from one cron job, every step was run **by hand** as the `pulsar` user.

### Cron

The `pulsar` user's crontab only runs `regulatejob.py` from the
eLWA_job_manager repository. When a correlator flag file
(`/home/eLWA/correlatorN` or `/home/jdowell/correlatorN`, where `N` matches the
node's `lwaucfN` hostname) exists, it sends `SIGSTOP` to the `pulsar` user's
reduction processes and records their PIDs in `/home/pulsar/<host>_pausedpids`.
When the flag file goes away, it resumes them with `SIGCONT`.

**A paused job looks exactly like a hung job.** Check for
`/home/pulsar/<host>_pausedpids` before deciding something is stuck.

`check_and_upload_results.py` also adds and removes a temporary cron job that
runs `psr_directory_size.py` every 10 minutes for the observation being
processed. That script records the largest size the working directory has
reached in `<workdir>/<PSR>.txt`.

### Manual workflow *(inferred)*

1. **Start a job.** On a processing node, as `pulsar`, `cd` into a working
   directory on local disk and run
   ```
   python /home/pulsar/bin/startpulsarprocess.py
   ```
   Each node/directory pair handles one observation at a time. If one is already
   running there, the script says so and exits.
2. **Watch it.** Progress goes to `<PSR>/<MJD>/reducepulsar.out`, and each step
   writes its own `*.out` file in the same directory (see
   [Working Directory Layout](#working-directory-layout)).
3. **Check and upload.** When `make` has finished, from inside `<PSR>/<MJD>/`:
   ```
   python /home/pulsar/bin/check_and_upload_results.py 1
   ```
   The argument `1` means "start the next observation afterwards". Use `0` to
   stop after this one.
4. **Clean up raw data** now and then, after confirming uploads landed in the
   archive:
   ```
   python /home/pulsar/bin/remove_completed_files2.py
   ```

### Recovery tools

| Script | Purpose |
|--------|---------|
| `remove_from_processing_db.py` | Run from a working directory; interactively removes that node/directory's `processing` entries (e.g. after a crash) |
| `add_pulsar_to_db.py <psr> <file1> <file2> <node> <dir>` | Register a run that was started by hand, so the rest of the pipeline knows about it |

## Script Details

### startpulsarprocess.py

Looks through `DATA_PATH/[BJ]*` for raw files named `06*_<id>`, oldest pulsar
directory first. A two-beam observation is a pair of files with consecutive
`<id>` values. An observation is skipped if:

- the pulsar is listed in `database/PulsarProcessing.skip`,
- the node isn't `lwaucf1`–`lwaucf3` and the pulsar is `J0034-0534` or
  `J0459-0210` (these need the bigger nodes),
- a file is already queued for deletion in the recent-data queue (`RDQ_PATH`),
- the two beam files differ in size by more than 0.24%,
- there isn't enough free disk space, or
- the files are not yet readable (still being written).

If one beam file is missing or empty, the observation is processed as a single
beam (a `singlebeam` marker file is created). Otherwise both beams are combined.
The script writes the Makefile with `makereducepulsar.py` and starts
`make -j6` (big nodes) or `make -j3` in the background.

### makereducepulsar.py

`makereducepulsar.py <PSR> <combine 0|1> <drxfile> [<drxfile2>]`

Prints a Makefile to stdout. It reads the pulsar's processing settings from
`database/LWAPulsarsList.db`, the timing model from `tzpar/<PSR>.par`, and the
DSPSR header template from `tzpar/hdr/<PSR>.hdr`. The default target builds, in
order:

| Target | Tools | Product per tuning (`drx_<MJD>_<PSR>_b<beam>t<1|2>…`) |
|--------|-------|------|
| `fits` | `drx2drxi.py`, `writePsrfits2D[Multi].py` | `_0001.fits` search-mode PSRFITS (deleted before upload) |
| `masks` / `weights` | `create_ignore_chan.py`, `rfifind`, PRESTO `rfifind.py` | `_rfifind.mask`, `_rfifind.weights`, `.ignorechan` |
| `pfds` | `prepfold` | `_{timing,search}_{masked,unmasked}_PSR_<name>.pfd` |
| `subs` | `psrfits_subband` | `_subs_0001.fits` |
| `dats` | `prepdata` | `_DM<dm>_topo_{masked,unmasked}.dat`, `_DM0.00_topo_{masked,unmasked}.dat` |
| `ar` | `dspsr`, plus `psrsh median_6.psh`, `pam`, `psradd` for single-pulse archives | `<MJD>_<PSR>_<freq>MHz.ar` (and `…_SP.ar`) |
| `singlepulse` | `prepsubband`, `single_pulse_search.py`, `crab_search.py`, `crab_plot.py` | `_singlepulse.{ps,tgz}`, `_scatteredsearch.ps`, `_scattersearch.tgz` |

When combining two beams, `combine_lwa2` merges all four tunings into
`drx_<MJD>_<PSR>_0001.fits`, which gets its own mask, subband file, four `.pfd`
files and four `.dat` files.

Many rules retry with different settings when a step fails. For example,
`prepfold` is re-run with larger `-nsub` values, and `dspsr` falls back from
GPU 2 → 1 → 0 → CPU.

### check_and_upload_results.py

`check_and_upload_results.py <start_next 0|1>`, run from inside `<PSR>/<MJD>/`.

1. Checks that the expected outputs exist:

   | | `.ar` | `_subs_*.fits` | `.pfd` |
   |---|---|---|---|
   | Single beam | 2 or 4 | 2 | 8 |
   | Combined | 4 or 8 | 5 | 20 |

   Exits with code 1, 2 or 3 if a count is wrong.
2. Deletes the large search-mode FITS files (everything except `_subs_`).
3. Refuses to upload if the directory is still over 110 GB (exit code 4).
4. Removes the `psr_directory_size.py` cron job for this pulsar.
5. `rsync`s `<MJD>/` to `lda10g.alliance.unm.edu:/FileStore/PulsarArchive/<PSR>/`.
   On failure it marks the entry `waiting` and exits with code 5.
6. Deletes the local working directory, marks the entry `copied`, and, if
   asked, runs `startpulsarprocess.py` and sets up the size-tracking cron job
   for the new observation.

### remove_completed_files.py / remove_completed_files2.py

For every `copied` entry, they queue both raw files for deletion with `rmrd -f`.
`remove_completed_files2.py` is the newer one: it marks entries `scheduled` and
clears out the previous run's `scheduled` entries. The older script deletes the
entries straight away. **Both cause raw data to be deleted, which cannot be
undone.**

### Helpers called from the Makefile

| Script | Purpose |
|--------|---------|
| `check_drx2drxi_result.py` | Fails the step if `drx2drxi.py` processed less than 99% of the data |
| `check_writepsrfits_result.py` | Fails the step if `writePsrfits2D` processed less than 99% of the data |
| `create_ignore_chan.py` | Builds the list of channels for `rfifind`/`prepfold` to ignore (band edges, roll-off) |
| `get_mask_percentage.py` | Fails if the rfifind mask zaps more than 40% of channels or intervals; used to decide whether single-pulse searches use the mask |
| `median_6.psh` | `psrsh` median-zap script for single-pulse archives |
| `rfifind.py`, `single_pulse_search.py` | Local copies of PRESTO scripts |
| `crab_search.py`, `crab_plot.py` | Scattered (giant) pulse search and plotting |

## Working Directory Layout

```
<workdir>/                          # one per node; tracked as node+dir in the DB
├── <PSR>.txt                       # peak directory size in MB (psr_directory_size.py)
└── <PSR>/
    └── <MJD>/
        ├── Make_<PSR>.psr          # generated Makefile
        ├── reducepulsar.out        # make output: start here when debugging
        ├── singlebeam              # present only for single-beam runs
        ├── drx2drxi_<n>.out
        ├── writepsrfits.out
        ├── *_rfifind.out
        ├── *_{timing,search}_{masked,unmasked}.out   # prepfold
        ├── *_subs.out              # psrfits_subband
        ├── dspsr_<freq>MHz.out
        └── …products listed above…
```

## Databases

### database/LWAPulsarsList.db: per-pulsar processing settings

One row per pulsar in table `LWAPulsars`. Every column is stored as text.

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
| `dspsrchans` | `dspsr -F <n>:D` |
| `dspsrT` | `dspsr -L` sub-integration length (s) |
| `subbanddstime` | `psrfits_subband -dstime` |
| `dosinglepulse` | `1` = also make single-pulse `dspsr` archives (`_SP.ar`) |
| `searchsinglepulse` | `1` = run the single-pulse search |
| `searchscatteredpulse` | `1` = run the scattered-pulse search |

### database/PulsarProcessing.db: job tracking

This file is in `.gitignore` and only exists on the cluster. The copy in
`database/old/` is empty. Schema *(inferred from the code)*:

```sql
CREATE TABLE processing (object text, filename1 text, filename2 text,
                         node text, dir text, status text);
```

`filename1` and `filename2` are the same file for single-beam runs. Status flow:

```
processing → copied → scheduled (raw data queued for deletion) → row removed
          ↘ waiting  (rsync failed; re-run check_and_upload_results.py)
```

### database/PulsarProcessing.skip

Pulsar names, one per line, that `startpulsarprocess.py` should never pick up.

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

## Configuration

Paths are set in `common.py`:

| Name | Value | Meaning |
|------|-------|---------|
| `DATA_PATH` | `/data/network/recent_data/pulsar/LK018` | Where raw observations arrive |
| `DATABASE_PATH` | `<repo>/database` | Both SQLite databases and the skip list |
| `TZPAR_PATH` | `<repo>/tzpar` | Timing models and DSPSR headers |
| `RDQ_PATH` | `/home/jdowell/ClusterManagement/recentDataQueue` | Pending `rmrd` deletions |

Other paths are hard-coded in the scripts themselves:

- **The repository is expected to be checked out at `/home/pulsar/bin`.** The
  generated Makefile and `check_and_upload_results.py` use this path directly.
- `/usr/local/extensions/Pulsar/` holds `drx2drxi.py`, `writePsrfits2D.py` and
  `writePsrfits2DMulti.py` (from the pulsar extension).
- `/usr/local/presto/` holds the PRESTO tools.
- Node names (`lwaucf1`, `lwaucf2`, `lwaucf3`, `lwaucf6`) decide `make -j`
  settings and which pulsars a node may process.

## Dependencies

- Python 2 **and** Python 3 (see Known Issues), [LSL](https://github.com/lwa-project/lsl), NumPy, SciPy, matplotlib
- The LSL [pulsar extension](https://github.com/lwa-project/pulsar): `drx2drxi.py`, `writePsrfits2D*.py`, `combine_lwa2`
- [PRESTO](https://github.com/scottransom/presto): `rfifind`, `prepfold`, `prepdata`, `prepsubband`, Python bindings
- [DSPSR](https://dspsr.sourceforge.net/) (with CUDA) and [PSRCHIVE](https://psrchive.sourceforge.net/): `dspsr`, `psrsh`, `pam`, `psradd`
- [psrfits_utils](https://github.com/scottransom/psrfits_utils): `psrfits_subband`
- `python-crontab`, `rsync`, `rmrd`, and passwordless SSH to `lda10g.alliance.unm.edu`

## Known Issues

These need fixing before the pipeline can run reliably:

- **Mixed Python 2/3.** `check_and_upload_results.py`, `rfifind.py` and
  `psr_directory_size.py` only run under Python 2. The generated Makefile calls
  `python` for some steps and `python3` for others.
- **`startpulsarprocess.py`** mixes tabs and spaces, which Python 3 rejects. It also has logic bugs:
  - `RDQ_PATH + "pulsar-*"` is missing a `/`.
  - Files are checked against the list of queue *files* instead of the list of
    file names *inside* them.
  - `result[0][0]` is read when `result` is empty.
- **`get_mask_percentage.py`** has a typo (`form __future__`), so it always
  fails. As a result, the single-pulse search always runs *without* the
  rfifind mask.
- **`makereducepulsar.py`**:
  - The second `dspsr` fallback for tuning 1 (around line 172) is a malformed
    command.
  - `dspsrchans > 1024` compares text to a number. Python 2 always treats that
    as true; Python 3 raises an error.
- `common.py` defines `TEMPLATE_PATH` for a `templates/` directory that doesn't exist.
- There is no script to create `PulsarProcessing.db`.
- Failures aren't recorded anywhere. Skipped observations, failed `make` runs
  and rsync errors only show up in terminal output and log files, and they are
  not reported back to `pulsar_monitoring`.

## Future Direction

The plan is to move this pipeline to the structure used by
[eLWA_job_manager](https://github.com/lwa-project/eLWA_job_manager):

- cron-driven stage scripts (discover → reduce → archive → clean),
- one job table with stage-specific failure statuses and an `updated` timestamp,
- a `report.py` that posts status to the public OpScreen dashboard.

`pulsar_monitoring` could then read that status and reschedule observations
that failed.

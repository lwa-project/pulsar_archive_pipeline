# pulsar_archive_pipeline

[![Paper](https://img.shields.io/badge/arXiv-1410.7422-blue.svg)](https://arxiv.org/pdf/1410.7422.pdf)

Software pipeline that reduces LWA pulsar monitoring observations and uploads the
results to the [LWA Pulsar Archive](https://lda10g.alliance.unm.edu/PulsarArchive/).
For the software environment needed to run it, see the LWA Software Library
[pulsar extension](https://github.com/lwa-project/pulsar).

For how to run it on the LWA UCF cluster (nodes, paths, restarting failed
jobs), see [RUNNING.md](RUNNING.md).

> **Status (December 2026):** reductions are being run by hand while the
> pipeline is being reworked. Everything in the reduction path now runs under
> Python 3, but there are known bugs (see [Known Issues](#known-issues)), and
> some archived results were affected by bugs fixed in December 2026 (see
> [Changes Affecting Archived Results](#changes-affecting-archived-results)). This README was reconstructed
> from the code, so treat anything marked *(inferred)* as a best guess and
> correct it when you learn otherwise.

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
  Raw DRX data arrives in DATA_PATH/<PSR>/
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

## Script Details

### startpulsarprocess.py

Looks through `DATA_PATH/[BJ]*` for raw files named `06*_<id>`, oldest pulsar
directory first, and records the directory it was run from as the job's
working directory. A two-beam observation is a pair of files with consecutive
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
`make -j8` (big nodes) or `make -j3` in the background.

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

The PSRFITS writer runs with `OMP_NUM_THREADS=8`. With the December 2026
pulsar extension it keeps up with its reader at 8 threads, so the limit costs
almost no time. It halves the writer's CPU use and keeps the load under make's
`-l14`, so other steps can start alongside it.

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
4. `rsync`s `<MJD>/` to `lda10g.alliance.unm.edu:/FileStore/PulsarArchive/<PSR>/`.
   On failure it marks the entry `waiting` and exits with code 5.
5. Deletes the local working directory, marks the entry `copied`, and, if
   asked, runs `startpulsarprocess.py` for the next observation.

It used to add and remove a `psr_directory_size.py` cron job for each
observation as well. That code is commented out because the removal step
didn't work under Python 3 and left stale cron entries behind.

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
| `check_writepsrfits_result.py` | Fails the step if `writePsrfits2D` processed less than 99% of the data, or if its log has no progress bar at all (a run that died before its first update) |
| `check_prepdata_result.py` | Fails the step if a `prepdata` time series (`.dat`) isn't the length its `.inf` gives (a run that died partway) |
| `create_ignore_chan.py` | Builds the list of channels for `rfifind`, `prepfold` and `prepsubband` to ignore (band edges, roll-off, known RFI). Calls PRESTO's `readfile`, so PRESTO's `bin/` must be on `PATH` |
| `get_mask_percentage.py` | Fails if the rfifind mask zaps more than 40% of channels or intervals; used to decide whether single-pulse searches use the mask. Uses PRESTO's `presto.rfifind` module |
| `median_6.psh` | `psrsh` median-zap script for single-pulse archives |
| `single_pulse_search.py` | Local copy of the PRESTO script |
| `crab_search.py`, `crab_plot.py` | Scattered (giant) pulse search and plotting |
| `create_station_metadata.py` | Writes `station_metadata.txt`, which names the station metadata bundle for each raw file. It matches each bundle by the raw file name in the bundle's `_metadata.txt`, and writes `not_found` instead of failing when there's no match. `--backfill` writes the same file for every MJD that still has bundles next to the raw data. Session numbers are sometimes reused, so the raw file name is the reliable key |

## Working Directory Layout

```
<workdir>/                          # one per node; tracked as node+dir in the DB
├── <PSR>.txt                       # peak directory size in MB (psr_directory_size.py; no longer run)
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

1. In `pulsar_monitoring`, run `addPulsar.py`, then create the pulsar's raw
   data directory (see [RUNNING.md](RUNNING.md#adding-a-pulsar-at-the-ucf)).
2. Here, add:
   - a row to `LWAPulsarsList.db` (copying a similar pulsar's settings is a good
     starting point),
   - `tzpar/<PSR>.par`, a timing model whose `PSR` line gives the name used in
     `.pfd` filenames,
   - `tzpar/hdr/<PSR>.hdr`, a DSPSR header template (see
     `tzpar/hdr/J1005+3015.hdr`). The Makefile appends `FREQ` and `DATAFILE`.

## Configuration

Paths are set in `common.py`: `DATA_PATH` (where raw observations arrive),
`DATABASE_PATH`, `TZPAR_PATH`, and `RDQ_PATH` (pending raw-data deletions).
Some paths and the node names are hard-coded in the scripts instead. The UCF
values are listed in [RUNNING.md](RUNNING.md#where-things-live).

## Dependencies

- Python 3, [LSL](https://github.com/lwa-project/lsl), NumPy, SciPy, matplotlib
- The LSL [pulsar extension](https://github.com/lwa-project/pulsar): `drx2drxi.py`, `writePsrfits2D*.py`, `combine_lwa2`
- [PRESTO](https://github.com/scottransom/presto): `rfifind`, `prepfold`, `prepdata`, `prepsubband`, `readfile`, Python bindings
- [DSPSR](https://dspsr.sourceforge.net/) (with CUDA) and [PSRCHIVE](https://psrchive.sourceforge.net/): `dspsr`, `psrsh`, `pam`, `psradd`
- [psrfits_utils](https://github.com/scottransom/psrfits_utils): `psrfits_subband`
- `rsync`, `rmrd`, and SSH access to the archive host

## Known Issues

These need fixing before the pipeline can run reliably:

- **`psr_directory_size.py`** is still Python 2 only. Nothing runs it any more.
- **`startpulsarprocess.py`** has logic bugs:
  - `RDQ_PATH + "pulsar-*"` is missing a `/`.
  - Files are checked against the list of queue *files* instead of the list of
    file names *inside* them.
  - `result[0][0]` is read when `result` is empty.
  - For two-beam observations, the check for files that aren't readable yet
    never fires, so a job can start on a file that's still being copied.
  - The error output of `makereducepulsar.py` is written into the Makefile
    along with its normal output, so any warning breaks the Makefile.
- **`remove_from_processing_db.py`** only accepts a capital `Y`.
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
- `common.py` defines `TEMPLATE_PATH` for a `templates/` directory that doesn't exist.
- There is no script to create `PulsarProcessing.db`.
- Failures aren't recorded anywhere. Skipped observations, failed `make` runs
  and rsync errors only show up in terminal output and log files, and they are
  not reported back to `pulsar_monitoring`.

## Changes Affecting Archived Results

Bugs fixed in December 2026 changed what the pipeline produces. Results in the
archive from before then were made with the old behaviour:

| Period | What happened | Products affected |
|--------|---------------|-------------------|
| March 2021 – December 2026 | `create_ignore_chan.py` wrote a debug line (the channel count) at the top of every `.ignorechan` file. PRESTO reads only the first non-blank line of that file, so it ignored just the last channel instead of the band edges and RFI ranges. | Everything built with `-ignorechan`: rfifind masks and weights, `prepfold` `.pfd` files, `prepsubband` single-pulse and scattered-pulse searches |
| At least July 2020 – December 2026 | `get_mask_percentage.py` had a syntax error and always failed, so single-pulse searches never used the rfifind mask. | Single-pulse search products (`_singlepulse.{ps,tgz}`) |
| October 2024 – December 2026 | A Python 3 change turned the single-pulse channel test into a real comparison, so pulsars with `dspsrchans` below 1024 (512 for 21 pulsars) got 512-channel `_SP.ar` files. Before and after this period they get 1024. | `…_SP.ar` single-pulse archives |
| August 2024 – December 2026 | The dspsr build installed in August 2024 (411c16da) wrote the par file's DM into the archive's RM: `get_rotation_measure()` read `DM` instead of `RM`. Only the header is wrong; the data were not Faraday-rotated (`RM_CORR` = 0). lwaucf2 ran an older dspsr until December 2026, and its archives have RM = 0. Fixed with a one-line patch in December 2026 (lwa-project/pulsar#22). | RM in the SUBINT header and HISTORY of `.ar` and `_SP.ar` files |

## Future Direction

The plan is to move this pipeline to the structure used by
[eLWA_job_manager](https://github.com/lwa-project/eLWA_job_manager):

- cron-driven stage scripts (discover → reduce → archive → clean),
- one job table with stage-specific failure statuses and an `updated` timestamp,
- a `report.py` that posts status to the public OpScreen dashboard.

`pulsar_monitoring` could then read that status and reschedule observations
that failed.

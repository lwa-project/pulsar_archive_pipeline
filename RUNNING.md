# Running the Pipeline at the UCF

How to run the pipeline on the LWA User Computing Facility (UCF) cluster. For
what the pipeline does and how its pieces fit together, see the
[README](README.md).

> **Status (December 2026):** reductions are being run by hand on lwaucf1–3
> while the pipeline is being reworked. Anything marked *(inferred)* was
> reconstructed from the code and hasn't been confirmed yet.

## Where Things Live

| What | Where |
|------|-------|
| User | `pulsar` |
| Processing nodes | `lwaucf1`, `lwaucf2`, `lwaucf3` |
| Working directory on each node | `/data/local/pulsar` |
| This repository | `/home/pulsar/bin` (the generated Makefile and `check_and_upload_results.py` assume this path) |
| Raw observations | `/data/network/recent_data/pulsar/LK018/<PSR>/` |
| Archive | `lda10g.alliance.unm.edu:/FileStore/PulsarArchive/<PSR>/` |
| Pending raw-data deletions | `/home/jdowell/ClusterManagement/recentDataQueue` |
| Pulsar extension scripts | `/usr/local/extensions/Pulsar/` |
| PRESTO | `/usr/local/presto/` |

The code also has settings for `lwaucf6`, but it isn't used for pulsar
reduction: it's older, different hardware.

Paths that the scripts read from `common.py`:

| Name | Value | Meaning |
|------|-------|---------|
| `DATA_PATH` | `/data/network/recent_data/pulsar/LK018` | Where raw observations arrive |
| `DATABASE_PATH` | `<repo>/database` | Both SQLite databases and the skip list |
| `TZPAR_PATH` | `<repo>/tzpar` | Timing models and DSPSR headers |
| `RDQ_PATH` | `/home/jdowell/ClusterManagement/recentDataQueue` | Pending `rmrd` deletions |

## Running a Reduction

Everything is run by hand as `pulsar`, except the one cron job described in
[Cron](#cron).

1. **Start a job.** On a processing node:
   ```
   cd /data/local/pulsar
   python /home/pulsar/bin/startpulsarprocess.py
   ```
   **Always run it from `/data/local/pulsar`.** The script records the current
   directory in `PulsarProcessing.db` and creates `<PSR>/<MJD>/` under it. The
   recovery tools also look jobs up by node and current directory, so they
   won't find a job started from somewhere else.

   Each node handles one observation at a time. If one is already running
   there, the script says so and exits.
2. **Watch it.** `make` output goes to `<PSR>/<MJD>/reducepulsar.out`, and each
   step writes its own `*.out` file in the same directory (see
   [Working Directory Layout](README.md#working-directory-layout)).
3. **Check and upload.** When `make` has finished, from inside `<PSR>/<MJD>/`:
   ```
   python /home/pulsar/bin/check_and_upload_results.py 1
   ```
   The `1` means "start the next observation afterwards". Use `0` to stop after
   this one. *(inferred)*
4. **Clean up raw data** now and then, after confirming the uploads landed in
   the archive:
   ```
   python /home/pulsar/bin/remove_completed_files2.py
   ```
   This queues the raw files for deletion with `rmrd`, **which cannot be
   undone.** Doing this by hand is deliberate: it keeps the pipeline from
   getting ahead of the time people have to check the results.

## Cron

The `pulsar` user's crontab only runs `regulatejob.py` from
[eLWA_job_manager](https://github.com/lwa-project/eLWA_job_manager)
(`pulsar_processing/regulatejob.py`). When a correlator flag file
(`/home/eLWA/correlatorN` or `/home/jdowell/correlatorN`, where `N` matches the
node's `lwaucfN` hostname) exists, it sends `SIGSTOP` to the `pulsar` user's
reduction processes and records their PIDs in `/home/pulsar/<host>_pausedpids`.
When the flag file goes away, it resumes them with `SIGCONT`.

**A paused job looks exactly like a hung job.** Check for
`/home/pulsar/<host>_pausedpids` before deciding something is stuck.

`check_and_upload_results.py` also adds and removes a temporary cron job that
runs `psr_directory_size.py` every 10 minutes for the observation being
processed. That script records the largest size the working directory has
reached in `/data/local/pulsar/<PSR>.txt`.

## When a Job Goes Wrong

### Restarting a job from scratch

1. Log into the node the job ran on and `cd /data/local/pulsar`.
2. Kill the job's `make` (and anything it started).
3. Remove the job from the processing database:
   ```
   python /home/pulsar/bin/remove_from_processing_db.py
   ```
   Answer with a capital `Y`. Anything else, including `y`, prints "Not
   removing" and leaves the entry in place.
4. Delete `<PSR>/<MJD>/`. `startpulsarprocess.py` stops with an error if that
   directory already exists.
5. Run `startpulsarprocess.py` again from `/data/local/pulsar`.

If the problem was a raw file that was still being copied, wait for the copy to
finish first, or the restart will pick up the same file and fail again.

### Re-running make by hand

If the Makefile is bad but the job is otherwise fine, you can fix the Makefile
and start `make` again without touching the database. In
`/data/local/pulsar/<PSR>/<MJD>/`:

1. Regenerate the Makefile, keeping error messages out of it:
   ```
   # two beams
   python /home/pulsar/bin/makereducepulsar.py <PSR> 1 <file1> <file2> > Make_<PSR>.psr 2> makefile.err

   # single beam
   python /home/pulsar/bin/makereducepulsar.py <PSR> 0 <file> > Make_<PSR>.psr 2> makefile.err
   ```
   Use the full paths to the raw files. They're in the `filename1` and
   `filename2` columns of the job's row in `PulsarProcessing.db`. A single-beam
   job also needs an empty `singlebeam` file in the directory.
2. Start `make` in the background:
   ```
   (time make -j6 -l14 -f Make_<PSR>.psr &) > reducepulsar.out 2>&1
   ```

### Recovery tools

| Script | Purpose |
|--------|---------|
| `remove_from_processing_db.py` | Run from `/data/local/pulsar`; interactively removes that node's `processing` entries |
| `add_pulsar_to_db.py <psr> <file1> <file2> <node> <dir>` | Register a run that was started by hand, so the rest of the pipeline knows about it |

### Common failures

- **`Make_<PSR>.psr:2: *** missing separator. Stop.`** `startpulsarprocess.py`
  writes both the output *and* the error messages of `makereducepulsar.py` into
  the Makefile. Any warning or error ends up at the top of the file, and
  `make` can't parse it. Look at the first few lines of the Makefile to see
  what went wrong, then fix the cause and
  [re-run make by hand](#re-running-make-by-hand).
- **`PermissionError: [Errno 13] Permission denied`** (usually seen at the top
  of the Makefile). A raw file was still being copied when the job started, and
  `rsync` doesn't make it readable until the copy is done. For two-beam jobs,
  `startpulsarprocess.py`'s check for unreadable files doesn't work, so it can
  start on a partial observation. Wait for the copy to finish, then
  [restart the job](#restarting-a-job-from-scratch).
- **`DeprecationWarning: setDaemon() is deprecated`** from
  `writePsrfits2DMulti.py`. Harmless. It's tracked in
  [lwa-project/pulsar#21](https://github.com/lwa-project/pulsar/issues/21).

## Adding a Pulsar at the UCF

After following [Adding a Pulsar](README.md#adding-a-pulsar), create the raw
data directory `/data/network/recent_data/pulsar/LK018/<PSR>`.

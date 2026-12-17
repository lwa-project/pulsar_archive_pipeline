#!/usr/bin/env python3

"""
Create the pulsar pipeline job database.
"""

import os
import sys
import sqlite3
import argparse

from common import DATABASE


SCHEMA = """CREATE TABLE jobs (id      INTEGER PRIMARY KEY,
                               psr     TEXT NOT NULL,
                               mjd     INTEGER NOT NULL,
                               file1   TEXT NOT NULL,
                               file2   TEXT,
                               mode    TEXT NOT NULL,
                               node    TEXT,
                               workdir TEXT,
                               status  TEXT NOT NULL,
                               reason  TEXT,
                               size    INTEGER,
                               attempts INTEGER NOT NULL DEFAULT 0,
                               acked   REAL,
                               acked_by TEXT,
                               ack_note TEXT,
                               created REAL NOT NULL,
                               updated REAL NOT NULL,
                               UNIQUE (file1))"""


def main(args):
    if os.path.exists(DATABASE):
        if not args.force:
            yes_no = input("Delete the existing database at %s? [y/N] " % DATABASE)
            if yes_no.lower() not in ('y', 'yes'):
                sys.exit(2)
        os.unlink(DATABASE)

    conn = sqlite3.connect(DATABASE)
    conn.execute(SCHEMA)
    conn.execute("CREATE INDEX jobs_status ON jobs (status)")
    conn.commit()
    conn.close()
    print("Created %s" % DATABASE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Create the pulsar pipeline job database",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter
        )
    parser.add_argument('-f', '--force', action='store_true',
                        help='replace an existing database without asking')
    args = parser.parse_args()
    main(args)

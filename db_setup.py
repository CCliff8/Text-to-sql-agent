"""
Build or load the DuckDB database the agent queries.

  python db_setup.py                         # TPC-H sample data (default, scale 0.1)
  python db_setup.py tpch --scale 0.5        # bigger TPC-H
  python db_setup.py import data/ --db shop.duckdb   # your own CSV / Parquet / JSON files

Whichever file you build, point the agent at it with DATABASE_PATH in .env.
An existing DuckDB file needs no import at all: just set DATABASE_PATH to it.
"""
import argparse
import re
import os

import duckdb

import config

DB_PATH = config.DATABASE_PATH

TPCH_TABLES = ("customer", "orders", "lineitem", "part", "supplier", "partsupp", "nation", "region")


class DatabaseNotReady(RuntimeError):
    """Raised when the database file does not exist yet."""


def setup_database(scale_factor: float = 0.1) -> None:
    conn = duckdb.connect(DB_PATH)
    try:
        existing = {t[0] for t in conn.execute("SHOW TABLES").fetchall()}

        if set(TPCH_TABLES).issubset(existing):
            row_count = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
            if row_count > 0:
                print(f"Database already loaded ({row_count:,} orders). Skipping setup.")
                return

        print(f"Loading TPC-H data at scale factor {scale_factor}...")
        conn.execute("INSTALL tpch")
        conn.execute("LOAD tpch")
        conn.execute(f"CALL dbgen(sf={float(scale_factor)})")

        for table in TPCH_TABLES:
            count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            print(f"  {table}: {count:,} rows")

        print("Done.")
    finally:
        conn.close()


def get_connection() -> duckdb.DuckDBPyConnection:
    """
    Read-only connection with filesystem/network access disabled, resource limits
    applied and the configuration locked, so SQL cannot read local files
    (read_csv, glob, ...) or loosen its own sandbox.
    """
    if not os.path.exists(DB_PATH):
        raise DatabaseNotReady(
            f"Database not found at {DB_PATH}. Build the TPC-H sample with `python db_setup.py`, load your own files with `python db_setup.py import <files>`, or set DATABASE_PATH in .env to an existing DuckDB file."
        )
    conn = duckdb.connect(
        DB_PATH,
        read_only=True,
        config={
            "enable_external_access": False,
            "memory_limit": config.DUCKDB_MEMORY_LIMIT,
            "threads": config.DUCKDB_THREADS,
        },
    )
    conn.execute("SET lock_configuration=true")
    return conn


# ── Importing your own files ──────────────────────────────────────────────────

_READERS = {
    ".csv": "read_csv_auto", ".tsv": "read_csv_auto", ".txt": "read_csv_auto",
    ".parquet": "read_parquet", ".pq": "read_parquet",
    ".json": "read_json_auto", ".jsonl": "read_json_auto", ".ndjson": "read_json_auto",
}


def _table_name(path: str, taken: set) -> str:
    """File name -> a safe table name that is not already used in this import."""
    name = re.sub(r"\W+", "_", os.path.splitext(os.path.basename(path))[0]).strip("_").lower() or "table"
    if name[0].isdigit():
        name = "t_" + name
    unique, n = name, 2
    while unique in taken:
        unique, n = f"{name}_{n}", n + 1
    taken.add(unique)
    return unique


def _expand(paths) -> list:
    files = []
    for p in paths:
        if os.path.isdir(p):
            files += sorted(os.path.join(p, f) for f in os.listdir(p)
                            if os.path.splitext(f)[1].lower() in _READERS and not f.startswith("."))
        elif os.path.isfile(p):
            files.append(p)
        else:
            raise FileNotFoundError(f"No such file or directory: {p}")
    unsupported = [f for f in files if os.path.splitext(f)[1].lower() not in _READERS]
    if unsupported:
        raise ValueError(f"Unsupported file type: {unsupported[0]} (supported: {', '.join(sorted(_READERS))})")
    if not files:
        raise ValueError("No CSV, Parquet or JSON files found to import.")
    return files


def import_files(paths, db_path: str, replace: bool = False) -> dict:
    """Load each file as one table (named after the file) and return {table: row_count}."""
    files = _expand(paths)
    conn = duckdb.connect(db_path)
    try:
        existing = {t[0].lower() for t in conn.execute("SHOW TABLES").fetchall()}
        taken = set() if replace else set(existing)
        loaded = {}
        for f in files:
            table = _table_name(f, taken)
            reader = _READERS[os.path.splitext(f)[1].lower()]
            verb = "CREATE OR REPLACE TABLE" if replace else "CREATE TABLE"
            conn.execute(f'{verb} "{table}" AS SELECT * FROM {reader}(?)', [os.path.abspath(f)])
            loaded[table] = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
        return loaded
    finally:
        conn.close()


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command")

    p_tpch = sub.add_parser("tpch", help="load the TPC-H benchmark (default)")
    p_tpch.add_argument("--scale", type=float, default=0.1, help="scale factor (default 0.1, ~27 MB)")

    p_imp = sub.add_parser("import", help="load CSV / Parquet / JSON files or folders as tables")
    p_imp.add_argument("paths", nargs="+", help="files or folders; each file becomes one table")
    p_imp.add_argument("--db", default=None, help="target DuckDB file (default: DATABASE_PATH, else data.duckdb)")
    p_imp.add_argument("--replace", action="store_true", help="overwrite tables that already exist")

    args = parser.parse_args(argv)
    if args.command == "import":
        explicit = os.getenv("DATABASE_PATH", "").strip()
        db = args.db or (config.DATABASE_PATH if explicit else os.path.join(os.path.dirname(__file__), "data.duckdb"))
        loaded = import_files(args.paths, db, replace=args.replace)
        for table, n in loaded.items():
            print(f"  {table}: {n:,} rows")
        print(f"Saved to {db}")
        print(f"Next: set DATABASE_PATH={db} in .env and restart the backend.")
    else:
        setup_database(getattr(args, "scale", 0.1))


if __name__ == "__main__":
    main()

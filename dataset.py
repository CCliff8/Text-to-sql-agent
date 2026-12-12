"""
Everything the agent needs to know about *which* dataset it is looking at.

The query loop (agent.py, tools.py) is dataset-agnostic; this module supplies the parts
that differ per database: a display name, notes for the system prompt, and the example
questions shown in the UI.

Resolution order, for notes and for suggestions:
  1. a file you provide (DATASET_NOTES_FILE / DATASET_SUGGESTIONS_FILE, or a sidecar
     `<database>.notes.md` / `<database>.suggestions.json` next to the database file)
  2. the built-in TPC-H text, when the database is the TPC-H benchmark
  3. notes generated from the database itself (row counts, declared keys, shared id columns)
"""
import json
import logging
import os
import re
from collections import defaultdict
from typing import List, Optional

import config
import db_setup
import tools

log = logging.getLogger(__name__)

TPCH_TABLES = {"customer", "orders", "lineitem", "part", "supplier", "partsupp", "nation", "region"}

TPCH_NOTES = """\
This is the TPC-H benchmark.
- Column names carry a table prefix: c_ customer, o_ orders, l_ lineitem, p_ part, s_ supplier, ps_ partsupp, n_ nation, r_ region.
- Join keys: orders.o_custkey = customer.c_custkey; lineitem.l_orderkey = orders.o_orderkey; lineitem.l_partkey = part.p_partkey; lineitem.l_suppkey = supplier.s_suppkey; partsupp(ps_partkey, ps_suppkey) links part and supplier; customer.c_nationkey and supplier.s_nationkey = nation.n_nationkey; nation.n_regionkey = region.r_regionkey.
- Revenue is SUM(l_extendedprice * (1 - l_discount)) over lineitem. o_totalprice is the order total.
- Order dates span 1992-1998. o_orderstatus is one of F, O, P. Dates are DATE type; use DATE '1995-01-01' syntax."""

_ID_COLUMN = re.compile(r"(^id$|_id$|id$|_key$|key$|_code$)", re.IGNORECASE)


def _read(path: Optional[str]) -> Optional[str]:
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as f:
        return f.read().strip() or None


def _sidecar(suffix: str) -> str:
    return os.path.splitext(db_setup.DB_PATH)[0] + suffix


def is_tpch() -> bool:
    return TPCH_TABLES.issubset({t.lower() for t in tools.load_schema()})


def dataset_name() -> str:
    if config.DATASET_NAME:
        return config.DATASET_NAME
    if is_tpch():
        return "TPC-H sample"
    return os.path.splitext(os.path.basename(db_setup.DB_PATH))[0]


# ── Notes ─────────────────────────────────────────────────────────────────────

def _auto_notes() -> str:
    """Facts read straight from the database: sizes, declared keys, likely join columns."""
    schema = tools.load_schema()
    lines = []

    counts = []
    for table in schema:
        res = tools.run_query(f"SELECT COUNT(*) AS n FROM {tools.table_ref(table)}")
        if "rows" in res:
            counts.append(f"{table} {res['rows'][0]['n']:,}")
    if counts:
        lines.append("- Row counts: " + ", ".join(counts) + ".")

    # Constraints declared in the database itself (reliable, but many imported files have none).
    keys = tools.run_query(
        "SELECT table_name, constraint_type, constraint_column_names AS cols, "
        "referenced_table, referenced_column_names AS refs "
        "FROM duckdb_constraints() "
        "WHERE database_name = current_database() AND constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY') "
        "ORDER BY table_name"
    )
    for row in keys.get("rows", []):
        cols = ", ".join(row["cols"] or [])
        if row["constraint_type"] == "PRIMARY KEY":
            lines.append(f"- {row['table_name']} primary key: ({cols}).")
        elif row.get("referenced_table"):
            lines.append(
                f"- Foreign key: {row['table_name']}({cols}) -> {row['referenced_table']}({', '.join(row['refs'] or [])})."
            )

    # Without declared keys, identically named id/key columns in several tables are the best join hint.
    if not any(line.startswith("- Foreign key") for line in lines):
        by_column = defaultdict(list)
        for table, cols in schema.items():
            for c in cols:
                if _ID_COLUMN.search(c["column"]):
                    by_column[c["column"].lower()].append(table)
        shared = [f"{col} in {', '.join(tables)}" for col, tables in by_column.items() if len(tables) > 1]
        if shared:
            lines.append("- Columns shared by several tables (likely join keys): " + "; ".join(shared[:20]) + ".")

    return "\n".join(lines)


def get_notes() -> str:
    """Text for the 'Dataset notes' section of the system prompt (never empty)."""
    custom = _read(config.DATASET_NOTES_FILE) or _read(_sidecar(".notes.md"))
    if custom:
        return custom
    if is_tpch():
        return TPCH_NOTES
    try:
        auto = _auto_notes()
    except Exception as e:  # notes are a convenience; never block the agent on them
        log.warning("Could not generate dataset notes: %s", e)
        auto = ""
    header = ("No hand-written notes for this database. Inspect the data with sample_table "
              "before relying on assumptions about value formats, units or dates.")
    return header + ("\n" + auto if auto else "")


# ── Suggestions ───────────────────────────────────────────────────────────────

def _load_suggestions_file(path: Optional[str]) -> Optional[List[dict]]:
    text = _read(path)
    if not text:
        return None
    try:
        items = json.loads(text)
        ok = [i for i in items if isinstance(i, dict) and i.get("label") and i.get("q")]
        return [{"label": str(i["label"]), "q": str(i["q"])} for i in ok] or None
    except (ValueError, TypeError):
        log.warning("Ignoring %s: expected a JSON list of {\"label\", \"q\"} objects.", path)
        return None


def get_suggestions() -> List[dict]:
    custom = _load_suggestions_file(config.DATASET_SUGGESTIONS_FILE) or _load_suggestions_file(_sidecar(".suggestions.json"))
    if custom:
        return custom
    if is_tpch():
        return config.TPCH_SUGGESTIONS
    tables = list(tools.load_schema())
    if not tables:
        return []
    out = [{"label": "What data is here?", "q": "What tables are in this database and how many rows does each one have?"}]
    for table in tables[:2]:
        out.append({"label": f"About {table}", "q": f"What does the {table} table contain? Show me a few example rows."})
    return out


def get_ui_config() -> dict:
    """What the frontend needs: suggestion pills, a placeholder question and the dataset's name."""
    suggestions = get_suggestions()
    return {
        "dataset": dataset_name(),
        "suggestions": suggestions,
        "placeholder": suggestions[0]["q"] if suggestions else "Ask a question about your data",
    }

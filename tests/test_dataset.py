"""The agent must work on any DuckDB database, not just TPC-H."""
import json

import duckdb
import pytest

import agent
import config
import dataset
import db_setup
import tools
from test_agent import FakeClient, reply, text, tool  # scripted Claude client


@pytest.fixture
def shop(tmp_path, monkeypatch):
    """A non-TPC-H database: declared keys, a view and a second schema."""
    path = str(tmp_path / "shop.duckdb")
    conn = duckdb.connect(path)
    conn.execute("CREATE TABLE products(product_id INTEGER PRIMARY KEY, name VARCHAR, price DECIMAL(8,2))")
    conn.execute("CREATE TABLE sales(sale_id INTEGER PRIMARY KEY, product_id INTEGER REFERENCES products(product_id), qty INTEGER, sold_on DATE)")
    conn.execute("INSERT INTO products VALUES (1,'Pen',1.50),(2,'Book',12.00)")
    conn.execute("INSERT INTO sales VALUES (1,1,10,DATE '2024-01-05'),(2,2,3,DATE '2024-02-10'),(3,1,5,DATE '2024-02-11')")
    conn.execute("CREATE VIEW revenue AS SELECT p.name, SUM(s.qty * p.price) AS total FROM sales s JOIN products p USING (product_id) GROUP BY p.name")
    conn.execute("CREATE SCHEMA archive")
    conn.execute("CREATE TABLE archive.old_sales(sale_id INTEGER, qty INTEGER)")
    conn.execute("INSERT INTO archive.old_sales VALUES (1, 2)")
    conn.close()
    monkeypatch.setattr(db_setup, "DB_PATH", path)
    tools.reset_state()
    agent.get_system_blocks.cache_clear()
    return path


def test_schema_includes_views_and_other_schemas(shop):
    schema = tools.load_schema()
    assert set(schema) == {"products", "sales", "revenue", "archive.old_sales"}
    assert "archive.old_sales(sale_id INTEGER, qty INTEGER)" in tools.get_schema_text()


def test_sample_table_works_for_views_and_schema_tables(shop):
    for name in ("revenue", "archive.old_sales", "PRODUCTS"):
        out = json.loads(tools.execute_tool("sample_table", {"table_name": name}))
        assert out["rows"], name


def test_sandbox_still_applies_to_other_schemas(shop):
    assert "error" in tools.run_query("DROP TABLE archive.old_sales")
    assert "error" in tools.run_query("INSERT INTO products VALUES (3,'x',1)")


def test_not_tpch_gets_generated_notes_and_name(shop):
    assert not dataset.is_tpch()
    assert dataset.dataset_name() == "shop"
    notes = dataset.get_notes()
    assert "TPC-H" not in notes and "l_extendedprice" not in notes
    assert "products 2" in notes and "sales 3" in notes
    assert "sales(product_id) -> products(product_id)" in notes   # declared foreign key
    assert "sales primary key: (sale_id)" in notes


def test_notes_without_declared_keys_fall_back_to_shared_columns(tmp_path, monkeypatch):
    path = str(tmp_path / "plain.duckdb")
    conn = duckdb.connect(path)
    conn.execute("CREATE TABLE a(user_id INT, x INT)")
    conn.execute("CREATE TABLE b(user_id INT, y INT)")
    conn.close()
    monkeypatch.setattr(db_setup, "DB_PATH", path)
    tools.reset_state()
    assert "user_id in a, b" in dataset.get_notes()


def test_tpch_keeps_its_builtin_notes(db):
    # the shared fixture has only two TPC-H tables, so it is NOT tpch ...
    assert not dataset.is_tpch()
    tools.reset_state()  # release the read-only connection before writing
    # ... but a full set of the eight tables is
    conn = duckdb.connect(db)
    for t in ("orders", "lineitem", "part", "supplier", "partsupp", "region"):
        conn.execute(f"CREATE TABLE {t}(x INT)")
    conn.close()
    tools.reset_state()
    assert dataset.is_tpch()
    assert dataset.get_notes() == dataset.TPCH_NOTES
    assert dataset.get_suggestions() == config.TPCH_SUGGESTIONS
    assert dataset.dataset_name() == "TPC-H sample"


def test_custom_notes_file_wins(shop, tmp_path, monkeypatch):
    f = tmp_path / "notes.md"
    f.write_text("Amounts are in euro cents.")
    monkeypatch.setattr(config, "DATASET_NOTES_FILE", str(f))
    assert dataset.get_notes() == "Amounts are in euro cents."


def test_sidecar_notes_and_suggestions_are_picked_up(shop):
    base = shop[: -len(".duckdb")]
    open(base + ".notes.md", "w").write("Prices exclude VAT.")
    open(base + ".suggestions.json", "w").write(json.dumps([{"label": "Best seller", "q": "Which product sold most?"}, {"bad": 1}]))
    assert dataset.get_notes() == "Prices exclude VAT."
    assert dataset.get_suggestions() == [{"label": "Best seller", "q": "Which product sold most?"}]
    assert dataset.get_ui_config()["placeholder"] == "Which product sold most?"


def test_broken_suggestions_file_is_ignored(shop, tmp_path, monkeypatch):
    f = tmp_path / "s.json"
    f.write_text("{not json")
    monkeypatch.setattr(config, "DATASET_SUGGESTIONS_FILE", str(f))
    labels = [s["label"] for s in dataset.get_suggestions()]
    assert labels[0] == "What data is here?" and "About products" in labels


def test_generic_suggestions_mention_real_tables(shop):
    qs = " ".join(s["q"] for s in dataset.get_suggestions())
    assert "products" in qs and "customer" not in qs


def test_system_prompt_is_built_from_the_dataset(shop):
    text = agent.get_system_blocks()[0]["text"]
    assert "sales(sale_id INTEGER" in text and "revenue(name" in text
    assert "sales(product_id) -> products(product_id)" in text
    assert "TPC-H" not in text and "c_custkey" not in text


def test_large_schema_is_sent_as_an_outline(shop, monkeypatch):
    monkeypatch.setattr(config, "SCHEMA_PROMPT_MAX_CHARS", 50)
    agent.get_system_blocks.cache_clear()
    text = agent.get_system_blocks()[0]["text"]
    assert "sales (4 columns)" in text and "sales(sale_id INTEGER" not in text
    assert "call get_schema" in text


def test_agent_runs_end_to_end_on_a_non_tpch_database(shop, monkeypatch):
    """Scripted model: run_sql against the shop database and answer from the result."""
    fake = FakeClient([
        reply(tool("run_sql", query="SELECT SUM(qty) AS n FROM sales")),
        reply(text("We sold 18 items."), stop="end_turn"),
    ])
    monkeypatch.setattr(agent, "get_client", lambda: fake)
    result = agent.run_agent("How many items did we sell?")
    assert result["answer"] == "We sold 18 items."
    assert result["error"] is None and result["sql"] == "SELECT SUM(qty) AS n FROM sales"


# ── importing your own files ──────────────────────────────────────────────────

@pytest.fixture
def files(tmp_path):
    d = tmp_path / "raw"
    d.mkdir()
    (d / "Cities 2024.csv").write_text("city,pop\nRome,2800000\nOslo,700000\n")
    (d / "events.jsonl").write_text('{"id":1,"kind":"a"}\n{"id":2,"kind":"b"}\n')
    duckdb.connect().execute(f"COPY (SELECT 1 AS k, 'x' AS v) TO '{d / 'pq.parquet'}' (FORMAT parquet)")
    (d / "notes.md").write_text("ignored: not a data file")
    return d


def test_import_folder_creates_one_table_per_file(files, tmp_path):
    db = str(tmp_path / "out.duckdb")
    loaded = db_setup.import_files([str(files)], db)
    assert loaded == {"cities_2024": 2, "events": 2, "pq": 1}
    conn = duckdb.connect(db, read_only=True)
    assert conn.execute("SELECT city FROM cities_2024 ORDER BY pop DESC").fetchone() == ("Rome",)


def test_import_does_not_overwrite_unless_asked(files, tmp_path):
    db = str(tmp_path / "out.duckdb")
    db_setup.import_files([str(files / "events.jsonl")], db)
    again = db_setup.import_files([str(files / "events.jsonl")], db)
    assert set(again) == {"events_2"}                      # kept the first, added a second
    assert set(db_setup.import_files([str(files / "events.jsonl")], db, replace=True)) == {"events"}


def test_import_rejects_bad_input(files, tmp_path):
    with pytest.raises(FileNotFoundError):
        db_setup.import_files([str(tmp_path / "nope.csv")], str(tmp_path / "x.duckdb"))
    with pytest.raises(ValueError):
        db_setup.import_files([str(files / "notes.md")], str(tmp_path / "x.duckdb"))
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(ValueError):
        db_setup.import_files([str(empty)], str(tmp_path / "x.duckdb"))


def test_imported_database_is_queryable_by_the_agent(files, tmp_path, monkeypatch):
    db = str(tmp_path / "out.duckdb")
    db_setup.import_files([str(files)], db)
    monkeypatch.setattr(db_setup, "DB_PATH", db)
    tools.reset_state()
    out = tools.run_query("SELECT COUNT(*) AS n FROM cities_2024")
    assert out["rows"] == [{"n": 2}]
    assert "cities_2024(city VARCHAR, pop BIGINT)" in tools.get_schema_text()


def test_cli_import_prints_next_step(files, tmp_path, capsys):
    db = str(tmp_path / "cli.duckdb")
    db_setup.main(["import", str(files), "--db", db])
    out = capsys.readouterr().out
    assert "cities_2024: 2 rows" in out and f"DATABASE_PATH={db}" in out

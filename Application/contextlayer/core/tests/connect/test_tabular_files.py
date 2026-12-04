"""Tests for Tabular Files Connector (CSV, TSV, Excel, Parquet)."""

from __future__ import annotations

import csv
from pathlib import Path

import openpyxl
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.connect.tabular_files import TabularFilesConnector


@pytest.fixture
def temp_tabular_workspace(tmp_path: Path) -> Path:
    # 1. Create a sample CSV
    csv_file = tmp_path / "customers.csv"
    with open(csv_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["id", "name", "revenue", "is_active", "registered_at", "metadata"])
        writer.writerow([1, "Acme Corp", 12500.50, "true", "2026-01-15T09:30:00", '{"tier": "gold"}'])
        writer.writerow([2, "Globex Inc", 4500.00, "false", "2026-02-01T14:20:00", '{"tier": "silver"}'])
        writer.writerow([3, "Soylent Corp", 89000.75, "true", "2026-03-10T11:00:00", '{"tier": "platinum"}'])

    # 2. Create a sample TSV
    tsv_file = tmp_path / "products.tsv"
    with open(tsv_file, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["sku", "title", "price", "stock"])
        writer.writerow(["SKU-001", "Widget A", "19.99", "150"])
        writer.writerow(["SKU-002", "Widget B", "29.50", "42"])

    # 3. Create a multi-sheet Excel file
    xlsx_file = tmp_path / "financials.xlsx"
    wb = openpyxl.Workbook()
    ws_q1 = wb.active
    ws_q1.title = "Q1_Summary"
    ws_q1.append(["department", "budget", "spend"])
    ws_q1.append(["Engineering", 500000, 480000])
    ws_q1.append(["Marketing", 200000, 210000])

    ws_q2 = wb.create_sheet(title="Q2_Summary")
    ws_q2.append(["department", "budget", "spend"])
    ws_q2.append(["Engineering", 520000, 500000])
    ws_q2.append(["Marketing", 220000, 195000])
    wb.save(xlsx_file)

    # 4. Create a Parquet file
    parquet_file = tmp_path / "metrics.parquet"
    table = pa.Table.from_pydict({
        "metric_id": [101, 102, 103],
        "metric_name": ["cpu_util", "mem_util", "disk_io"],
        "value": [78.5, 62.1, 14.8],
        "is_alert": [False, False, True],
    })
    pq.write_table(table, parquet_file)

    return tmp_path


def test_tabular_files_connector_capabilities():
    conn = TabularFilesConnector()
    caps = conn.capabilities()
    assert caps.incremental is True
    assert caps.capture_tier == "T5"
    assert "filesystem" in [m.key for m in conn.auth_methods()]


def test_tabular_files_test_and_discovery(temp_tabular_workspace: Path):
    conn = TabularFilesConnector()
    config = {"path": str(temp_tabular_workspace)}

    # Test
    test_res = conn.test(config)
    assert test_res.ok is True
    assert "tabular file(s)" in test_res.detail

    # Discover
    discovered = conn.discover(config)
    names = {obj.object_name for obj in discovered}

    assert "customers.csv" in names
    assert "products.tsv" in names
    assert "financials.xlsx:Q1_Summary" in names
    assert "financials.xlsx:Q2_Summary" in names
    assert "metrics.parquet" in names

    # Inspect CSV column inference
    csv_obj = next(o for o in discovered if o.object_name == "customers.csv")
    col_map = {c["name"]: c["type"] for c in csv_obj.columns}
    assert col_map["id"] == "integer"
    assert col_map["name"] == "text"
    assert col_map["revenue"] == "numeric"
    assert col_map["is_active"] == "boolean"
    assert col_map["registered_at"] == "timestamp"
    assert col_map["metadata"] == "json"


def test_tabular_files_read_csv(temp_tabular_workspace: Path):
    conn = TabularFilesConnector()
    csv_path = str(temp_tabular_workspace / "customers.csv")

    rows = list(conn.read(config={"path": csv_path}, spec={"path": csv_path, "limit": 2}))
    assert len(rows) == 2
    assert rows[0]["name"] == "Acme Corp"
    assert rows[1]["name"] == "Globex Inc"


def test_tabular_files_read_excel(temp_tabular_workspace: Path):
    conn = TabularFilesConnector()
    xlsx_path = str(temp_tabular_workspace / "financials.xlsx")

    rows_q1 = list(conn.read(config={}, spec={"schema_name": f"{xlsx_path}#Q1_Summary"}))
    assert len(rows_q1) == 2
    assert rows_q1[0]["department"] == "Engineering"

    rows_q2 = list(conn.read(config={}, spec={"schema_name": f"{xlsx_path}#Q2_Summary"}))
    assert len(rows_q2) == 2
    assert rows_q2[0]["department"] == "Engineering"


def test_tabular_files_read_parquet(temp_tabular_workspace: Path):
    conn = TabularFilesConnector()
    pq_path = str(temp_tabular_workspace / "metrics.parquet")

    rows = list(conn.read(config={}, spec={"schema_name": pq_path}))
    assert len(rows) == 3
    assert rows[0]["metric_name"] == "cpu_util"
    assert rows[2]["is_alert"] is True


def test_tabular_files_profile(temp_tabular_workspace: Path):
    conn = TabularFilesConnector()
    config = {"path": str(temp_tabular_workspace / "customers.csv")}

    profiles = conn.profile(config, sample_limit=10)
    col_profiles = {p.column_name: p for p in profiles}

    assert "revenue" in col_profiles
    assert col_profiles["revenue"].row_count == 3
    assert col_profiles["revenue"].distinct_count == 3

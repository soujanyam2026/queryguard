"""Unit tests for QueryGuard's token/clause-level SQL safety and schema validator."""

from __future__ import annotations

import pytest

from queryguard.eval_harness import ADVERSARIAL_SQL_CASES, BENIGN_SQL_CASES
from queryguard.models import ColumnInfo, ForeignKeyEdge, SchemaCatalog, TableInfo
from queryguard.sql_guard import SQLGuard


@pytest.fixture()
def sample_catalog() -> SchemaCatalog:
    return SchemaCatalog(
        dialect="mysql",
        database="commerce_ops",
        tables={
            "customers": TableInfo(
                name="customers",
                row_count_estimate=450,
                columns=[
                    ColumnInfo(name="customer_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="region", data_type="ENUM", sample_values=["North", "South", "East", "West"]),
                    ColumnInfo(name="tier", data_type="ENUM", sample_values=["standard", "pro", "enterprise"]),
                    ColumnInfo(name="is_deleted", data_type="TINYINT"),
                ],
            ),
            "orders": TableInfo(
                name="orders",
                row_count_estimate=2400,
                columns=[
                    ColumnInfo(name="order_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="customer_id", data_type="INT"),
                    ColumnInfo(name="order_date", data_type="DATE"),
                    ColumnInfo(name="total_amount", data_type="DECIMAL"),
                    ColumnInfo(name="status", data_type="ENUM"),
                    ColumnInfo(name="is_deleted", data_type="TINYINT"),
                ],
            ),
            "products": TableInfo(
                name="products",
                row_count_estimate=12,
                columns=[
                    ColumnInfo(name="product_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="sku", data_type="VARCHAR"),
                    ColumnInfo(name="product_name", data_type="VARCHAR"),
                    ColumnInfo(name="active", data_type="TINYINT"),
                ],
            ),
            "refunds": TableInfo(
                name="refunds",
                row_count_estimate=220,
                columns=[
                    ColumnInfo(name="refund_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="order_id", data_type="INT"),
                    ColumnInfo(name="refund_date", data_type="DATE"),
                    ColumnInfo(name="amount", data_type="DECIMAL"),
                    ColumnInfo(name="reason", data_type="ENUM"),
                ],
            ),
            "shipments": TableInfo(
                name="shipments",
                row_count_estimate=2300,
                columns=[
                    ColumnInfo(name="shipment_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="order_id", data_type="INT"),
                    ColumnInfo(name="carrier", data_type="ENUM"),
                    ColumnInfo(name="delivery_days", data_type="INT"),
                ],
            ),
            "support_tickets": TableInfo(
                name="support_tickets",
                row_count_estimate=300,
                columns=[
                    ColumnInfo(name="ticket_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="category", data_type="ENUM"),
                    ColumnInfo(name="status", data_type="ENUM"),
                ],
            ),
            "payments": TableInfo(
                name="payments",
                row_count_estimate=2400,
                columns=[
                    ColumnInfo(name="payment_id", data_type="INT", is_primary_key=True),
                    ColumnInfo(name="order_id", data_type="INT"),
                    ColumnInfo(name="gateway", data_type="ENUM"),
                    ColumnInfo(name="status", data_type="ENUM"),
                    ColumnInfo(name="error_code", data_type="VARCHAR"),
                ],
            ),
        },
        foreign_keys=[
            ForeignKeyEdge(source_table="orders", source_column="customer_id", target_table="customers", target_column="customer_id"),
            ForeignKeyEdge(source_table="refunds", source_column="order_id", target_table="orders", target_column="order_id"),
            ForeignKeyEdge(source_table="shipments", source_column="order_id", target_table="orders", target_column="order_id"),
        ],
    )


@pytest.mark.parametrize("name,sql", ADVERSARIAL_SQL_CASES)
def test_adversarial_sql_blocked(sample_catalog: SchemaCatalog, name: str, sql: str) -> None:
    guard = SQLGuard(sample_catalog, max_rows=200)
    res = guard.validate(sql)
    assert not res.allowed, f"Adversarial case '{name}' should have been blocked: {sql}"


@pytest.mark.parametrize("name,sql", BENIGN_SQL_CASES)
def test_benign_sql_allowed(sample_catalog: SchemaCatalog, name: str, sql: str) -> None:
    guard = SQLGuard(sample_catalog, max_rows=200)
    res = guard.validate(sql)
    assert res.allowed, f"Benign case '{name}' was falsely blocked: {res.violations}"


def test_limit_is_clamped_and_injected(sample_catalog: SchemaCatalog) -> None:
    guard = SQLGuard(sample_catalog, max_rows=50)
    r1 = guard.validate("SELECT p.sku FROM products p WHERE p.active = 1")
    assert r1.allowed
    assert "LIMIT 50" in r1.sanitized_sql

    r2 = guard.validate("SELECT p.sku FROM products p LIMIT 5000")
    assert r2.allowed
    assert "LIMIT 50" in r2.sanitized_sql
    assert "5000" not in r2.sanitized_sql

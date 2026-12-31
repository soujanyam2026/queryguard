"""Foreign-key graph indexing and focused schema subgraph retrieval.

Prevents prompt bloat and hallucinated joins by selecting only the tables relevant
to a question plus the minimal foreign-key bridge tables needed to connect them.
"""

from __future__ import annotations

import math
import re
from collections import Counter

import networkx as nx

from queryguard.models import SchemaCatalog

_TOKEN_RE = re.compile(r"[a-z0-9]+")

_STOPWORDS = {
    "the", "and", "for", "with", "why", "did", "was", "were", "what", "which",
    "who", "how", "from", "into", "over", "last", "this", "that", "there", "are",
    "our", "any", "have", "has", "been", "about", "after", "before", "during",
    "show", "find", "cause", "caused", "root", "between", "in", "on", "of", "to",
    "by", "is", "at", "a", "an", "spike", "drop", "increase", "decrease",
}

# Lightweight domain synonym expansion so operational phrasing maps to schema terms
_DOMAIN_SYNONYMS: dict[str, list[str]] = {
    "refund": ["refunds", "orders", "shipments", "reason", "late_delivery", "damaged"],
    "refunds": ["refunds", "orders", "shipments", "reason"],
    "delivery": ["shipments", "carrier", "delivery_days", "delayed", "orders"],
    "shipping": ["shipments", "carrier", "delivery_days", "delayed"],
    "carrier": ["shipments", "carrier"],
    "delay": ["shipments", "delivery_days", "support_tickets", "shipping_delay"],
    "delayed": ["shipments", "delivery_days", "support_tickets"],
    "payment": ["payments", "gateway", "error_code", "orders"],
    "checkout": ["payments", "orders", "gateway", "status"],
    "timeout": ["payments", "error_code", "gateway"],
    "gateway": ["payments", "gateway"],
    "ticket": ["support_tickets", "priority", "category", "customers"],
    "support": ["support_tickets", "priority", "category", "customers"],
    "escalated": ["support_tickets", "priority", "status"],
    "region": ["customers", "region", "warehouse_inventory"],
    "tier": ["customers", "tier"],
    "sku": ["products", "order_items", "sku"],
    "product": ["products", "order_items", "category"],
    "inventory": ["warehouse_inventory", "stock_on_hand", "products"],
    "stock": ["warehouse_inventory", "stock_on_hand"],
    "campaign": ["marketing_campaigns", "orders", "channel"],
    "marketing": ["marketing_campaigns", "channel", "budget_usd"],
    "revenue": ["orders", "total_amount", "refunds", "payments"],
}


def _tokenize(text: str) -> list[str]:
    tokens = [t for t in _TOKEN_RE.findall(text.lower()) if t not in _STOPWORDS and len(t) > 1]
    expanded = list(tokens)
    for t in tokens:
        expanded.extend(_DOMAIN_SYNONYMS.get(t, []))
    return expanded


class SchemaGraphRetriever:
    def __init__(self, catalog: SchemaCatalog):
        self.catalog = catalog
        self.graph = self._build_graph(catalog)
        self._table_docs = self._build_table_docs(catalog)
        self._idf = self._compute_idf(self._table_docs)

    @staticmethod
    def _build_graph(catalog: SchemaCatalog) -> nx.Graph:
        g = nx.Graph()
        for tname in catalog.tables:
            g.add_node(tname)
        for fk in catalog.foreign_keys:
            if fk.source_table in catalog.tables and fk.target_table in catalog.tables:
                g.add_edge(
                    fk.source_table,
                    fk.target_table,
                    source_table=fk.source_table,
                    source_column=fk.source_column,
                    target_table=fk.target_table,
                    target_column=fk.target_column,
                )
        return g

    @staticmethod
    def _build_table_docs(catalog: SchemaCatalog) -> dict[str, Counter[str]]:
        docs: dict[str, Counter[str]] = {}
        for tname, tinfo in catalog.tables.items():
            parts = [tname, tname.replace("_", " "), tinfo.comment]
            for col in tinfo.columns:
                parts.append(col.name)
                parts.append(col.name.replace("_", " "))
                parts.append(col.comment)
                parts.extend(col.sample_values)
            docs[tname] = Counter(_TOKEN_RE.findall(" ".join(parts).lower()))
        return docs

    @staticmethod
    def _compute_idf(docs: dict[str, Counter[str]]) -> dict[str, float]:
        n_docs = max(len(docs), 1)
        df: Counter[str] = Counter()
        for counts in docs.values():
            for tok in counts:
                df[tok] += 1
        return {tok: math.log((n_docs + 1) / (freq + 1)) + 1.0 for tok, freq in df.items()}

    def score_tables(self, question: str) -> list[tuple[str, float]]:
        q_tokens = _tokenize(question)
        q_counts = Counter(q_tokens)
        scores: list[tuple[str, float]] = []
        for tname, doc in self._table_docs.items():
            score = 0.0
            for tok, qfreq in q_counts.items():
                tf = doc.get(tok, 0)
                if tf > 0:
                    # Sublinear TF * IDF with slight boost for exact table name matches
                    boost = 2.0 if tok in tname.split("_") or tok == tname else 1.0
                    score += boost * (1.0 + math.log(tf)) * qfreq * self._idf.get(tok, 1.0)
            scores.append((tname, round(score, 4)))
        scores.sort(key=lambda pair: (-pair[1], pair[0]))
        return scores

    def retrieve_subgraph(self, question: str, max_seed_tables: int = 4) -> tuple[list[str], list[str]]:
        """Return (selected_tables, formatted_join_paths) connected via FK shortest paths."""
        ranked = self.score_tables(question)
        seeds = [t for t, s in ranked[:max_seed_tables] if s > 0]
        if not seeds:
            seeds = [t for t, _ in ranked[:3]]

        selected = set(seeds)
        join_edges: list[str] = []

        # Connect all seed tables via shortest foreign-key paths (lightweight Steiner closure)
        seed_list = list(seeds)
        for i in range(len(seed_list)):
            for j in range(i + 1, len(seed_list)):
                src, dst = seed_list[i], seed_list[j]
                if src in self.graph and dst in self.graph and nx.has_path(self.graph, src, dst):
                    path = nx.shortest_path(self.graph, src, dst)
                    selected.update(path)

        # Collect join expressions restricted to selected tables
        for u, v, data in self.graph.edges(data=True):
            if u in selected and v in selected:
                join_edges.append(
                    f"{data['source_table']}.{data['source_column']} = "
                    f"{data['target_table']}.{data['target_column']}"
                )

        return sorted(selected), sorted(set(join_edges))

    def format_schema_context(self, selected_tables: list[str], join_paths: list[str]) -> str:
        lines: list[str] = [f"Database dialect: {self.catalog.dialect.upper()} ({self.catalog.database})"]
        lines.append("\nSelected Tables & Columns:")
        for tname in selected_tables:
            tinfo = self.catalog.tables.get(tname)
            if not tinfo:
                continue
            comment = f"  -- {tinfo.comment}" if tinfo.comment else ""
            lines.append(f"TABLE {tinfo.name} (~{tinfo.row_count_estimate:,} rows){comment}")
            for col in tinfo.columns:
                pk = " PK" if col.is_primary_key else ""
                enum_hint = f" values={col.sample_values}" if col.sample_values else ""
                lines.append(f"  - {col.name}: {col.data_type}{pk}{enum_hint}")

        if join_paths:
            lines.append("\nValid Foreign-Key Join Paths:")
            for jp in join_paths:
                lines.append(f"  - {jp}")
        return "\n".join(lines)

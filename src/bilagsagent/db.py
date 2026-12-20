"""SQLite storage. Amounts are stored in øre (integers) to avoid rounding errors."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from . import seed
from .ledger import normalise_invoice_number

SCHEMA = """
-- Ledger tables (what Tripletex would hold)
CREATE TABLE accounts (
    number TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL,
    purchase_allowed INTEGER NOT NULL, typical_vat_code TEXT, note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE vat_codes (
    code TEXT PRIMARY KEY, description TEXT NOT NULL, rate REAL NOT NULL, method TEXT NOT NULL
);
CREATE TABLE suppliers (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, org_number TEXT NOT NULL UNIQUE, country TEXT NOT NULL,
    default_account TEXT REFERENCES accounts(number), default_vat_code TEXT
);
CREATE TABLE vouchers (
    id INTEGER PRIMARY KEY, supplier_id TEXT NOT NULL REFERENCES suppliers(id),
    invoice_number TEXT NOT NULL, invoice_number_norm TEXT NOT NULL, date TEXT NOT NULL,
    total_ore INTEGER NOT NULL, UNIQUE (supplier_id, invoice_number_norm)
);
CREATE TABLE voucher_lines (
    voucher_id INTEGER NOT NULL REFERENCES vouchers(id),
    account TEXT NOT NULL REFERENCES accounts(number), vat_code TEXT NOT NULL REFERENCES vat_codes(code),
    amount_ore INTEGER NOT NULL
);

-- Application tables (always local)
CREATE TABLE inbox (id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE drafts (
    id INTEGER PRIMARY KEY, invoice_id TEXT, supplier_id TEXT, invoice_number TEXT,
    invoice_number_norm TEXT, total_ore INTEGER,
    kind TEXT NOT NULL CHECK (kind IN ('proposal', 'manual')),
    reason TEXT CHECK (reason IS NULL OR reason IN ('duplicate', 'discrepancy', 'missing_info', 'needs_review')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected')),
    current_version INTEGER NOT NULL DEFAULT 1,
    flags TEXT NOT NULL DEFAULT '[]',
    voucher_id INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
-- Every change to a draft is a new version. Approval is always of one specific version.
CREATE TABLE draft_versions (
    draft_id INTEGER NOT NULL REFERENCES drafts(id), version INTEGER NOT NULL,
    lines TEXT NOT NULL, rationale TEXT NOT NULL, confidence REAL,
    author TEXT NOT NULL, change_reason TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (draft_id, version)
);
CREATE TABLE audit_log (
    id INTEGER PRIMARY KEY, ts TEXT NOT NULL DEFAULT (datetime('now')), actor TEXT NOT NULL,
    action TEXT NOT NULL, arguments TEXT NOT NULL, ok INTEGER NOT NULL, result TEXT NOT NULL
);
CREATE INDEX idx_drafts_supplier_invoice ON drafts (supplier_id, invoice_number_norm);
"""


def to_ore(kroner: float) -> int:
    return round(kroner * 100)


def to_kroner(ore: int) -> float:
    return ore / 100


def default_path() -> Path:
    return Path(os.environ.get("BILAGSAGENT_DB", "bilagsagent.db"))


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or default_path()))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def reset(conn: sqlite3.Connection) -> None:
    """Drop everything and load the synthetic data from seed.py."""
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    conn.execute("PRAGMA foreign_keys = OFF")
    for t in tables:
        conn.execute(f"DROP TABLE {t}")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)

    conn.executemany("INSERT INTO accounts VALUES (?,?,?,?,?,?)",
                     [(n, name, t, int(ok), vat, note)
                      for n, (name, t, ok, vat, note) in seed.CHART_OF_ACCOUNTS.items()])
    conn.executemany("INSERT INTO vat_codes VALUES (?,?,?,?)",
                     [(c, d, r, m) for c, (d, r, m) in seed.VAT_CODES.items()])
    conn.executemany("INSERT INTO suppliers VALUES (?,?,?,?,?,?)",
                     [(i, n, o, c, a, v or None) for i, (n, o, c, a, v) in seed.SUPPLIERS.items()])
    conn.executemany("INSERT INTO inbox VALUES (?,?)",
                     [(inv["id"], json.dumps(inv, ensure_ascii=False)) for inv in seed.INVOICES])
    for sup, number, date, total, lines in seed.HISTORY:
        cur = conn.execute("INSERT INTO vouchers (supplier_id, invoice_number, invoice_number_norm, date, total_ore)"
                           " VALUES (?,?,?,?,?)", (sup, number, normalise_invoice_number(number), date, to_ore(total)))
        conn.executemany("INSERT INTO voucher_lines VALUES (?,?,?,?)",
                         [(cur.lastrowid, a, v, to_ore(amt)) for a, v, amt in lines])
    for d in seed.QUEUED_DRAFTS:
        conn.execute("INSERT INTO inbox VALUES (?,?)", (d["invoice"]["id"], json.dumps(d["invoice"], ensure_ascii=False)))
        cur = conn.execute(
            "INSERT INTO drafts (invoice_id, supplier_id, invoice_number, invoice_number_norm, total_ore, kind)"
            " VALUES (?,?,?,?,?, 'proposal')",
            (d["invoice"]["id"], d["supplier_id"], d["invoice_number"], normalise_invoice_number(d["invoice_number"]),
             to_ore(d["total"])))
        conn.execute("INSERT INTO draft_versions (draft_id, version, lines, rationale, author) VALUES (?,1,?,?,?)",
                     (cur.lastrowid, json.dumps([{"account": a, "vat_code": v, "amount": amt}
                                                 for a, v, amt in d["lines"]]), d["rationale"], "agent"))
    conn.commit()

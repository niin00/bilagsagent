"""The accounting system behind the agent.

`Ledger` is the boundary between the agent's tools and the accounting system.
Two implementations:

- `SqliteLedger`: deterministic local data from seed.py. Used by tests and the
  evaluation, so results are reproducible.
- `TripletexLedger`: the Tripletex API test environment (api-test.tripletex.tech).
  Used for the demo. Not implemented yet: it needs a test account to verify
  against (see the class docstring).

The approval queue, inbox and audit log are NOT part of the ledger. They belong
to this application and stay local regardless of backend.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


def normalise_invoice_number(number: str) -> str:
    """'FG 1126', 'fg-1126' and 'FG-1126' are the same invoice number."""
    return re.sub(r"[^0-9A-Z]", "", number.upper())


@dataclass(frozen=True)
class Account:
    number: str
    name: str
    type: str
    purchase_allowed: bool
    typical_vat_code: str | None
    note: str


@dataclass(frozen=True)
class VatCode:
    code: str
    description: str
    rate: float
    method: str  # "invoice" | "reverse" | "none"


@dataclass(frozen=True)
class Supplier:
    id: str
    name: str
    org_number: str
    country: str
    default_account: str | None
    default_vat_code: str | None


@dataclass(frozen=True)
class PostedLine:
    account: str
    vat_code: str
    amount_ore: int


@dataclass(frozen=True)
class PostedVoucher:
    id: int
    supplier_id: str
    invoice_number: str
    date: str
    total_ore: int
    lines: tuple[PostedLine, ...]


@runtime_checkable
class Ledger(Protocol):
    def accounts(self) -> list[Account]: ...
    def account(self, number: str) -> Account | None: ...
    def vat_codes(self) -> list[VatCode]: ...
    def vat_code(self, code: str) -> VatCode | None: ...
    def supplier_by_org_number(self, org_number: str) -> Supplier | None: ...
    def search_suppliers(self, name: str) -> list[Supplier]: ...
    def vouchers_for_supplier(self, supplier_id: str, limit: int | None = None) -> list[PostedVoucher]: ...
    def post_voucher(self, supplier_id: str, invoice_number: str, date: str, total_ore: int,
                     lines: list[PostedLine]) -> int: ...


class SqliteLedger:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def accounts(self) -> list[Account]:
        return [self._account(r) for r in self.conn.execute("SELECT * FROM accounts ORDER BY number")]

    def account(self, number: str) -> Account | None:
        r = self.conn.execute("SELECT * FROM accounts WHERE number = ?", (number,)).fetchone()
        return self._account(r) if r else None

    def vat_codes(self) -> list[VatCode]:
        return [VatCode(**dict(r)) for r in self.conn.execute("SELECT * FROM vat_codes ORDER BY code")]

    def vat_code(self, code: str) -> VatCode | None:
        r = self.conn.execute("SELECT * FROM vat_codes WHERE code = ?", (code,)).fetchone()
        return VatCode(**dict(r)) if r else None

    def supplier_by_org_number(self, org_number: str) -> Supplier | None:
        if not org_number:
            return None
        r = self.conn.execute("SELECT * FROM suppliers WHERE org_number = ?", (org_number,)).fetchone()
        return Supplier(**dict(r)) if r else None

    def search_suppliers(self, name: str) -> list[Supplier]:
        rows = self.conn.execute("SELECT * FROM suppliers WHERE lower(name) LIKE ?", (f"%{name.lower()}%",))
        return [Supplier(**dict(r)) for r in rows]

    def vouchers_for_supplier(self, supplier_id: str, limit: int | None = None) -> list[PostedVoucher]:
        sql = "SELECT * FROM vouchers WHERE supplier_id = ? ORDER BY date DESC"
        rows = self.conn.execute(sql + (" LIMIT ?" if limit else ""), (supplier_id, limit) if limit else (supplier_id,))
        out = []
        for v in rows.fetchall():
            lines = self.conn.execute("SELECT account, vat_code, amount_ore FROM voucher_lines WHERE voucher_id = ?",
                                      (v["id"],)).fetchall()
            out.append(PostedVoucher(v["id"], v["supplier_id"], v["invoice_number"], v["date"], v["total_ore"],
                                     tuple(PostedLine(**dict(ln)) for ln in lines)))
        return out

    def post_voucher(self, supplier_id: str, invoice_number: str, date: str, total_ore: int,
                     lines: list[PostedLine]) -> int:
        cur = self.conn.execute(
            "INSERT INTO vouchers (supplier_id, invoice_number, invoice_number_norm, date, total_ore)"
            " VALUES (?,?,?,?,?)",
            (supplier_id, invoice_number, normalise_invoice_number(invoice_number), date, total_ore))
        self.conn.executemany("INSERT INTO voucher_lines VALUES (?,?,?,?)",
                              [(cur.lastrowid, ln.account, ln.vat_code, ln.amount_ore) for ln in lines])
        return cur.lastrowid

    @staticmethod
    def _account(r: sqlite3.Row) -> Account:
        d = dict(r)
        d["purchase_allowed"] = bool(d["purchase_allowed"])
        return Account(**d)


class TripletexLedger:
    """Tripletex API v2, test environment. NOT IMPLEMENTED YET.

    Planned mapping, to verify against the test account's OpenAPI docs
    (https://api-test.tripletex.tech/v2-docs/) before implementing:

    - auth:            create a session token from consumer + employee token,
                       then HTTP Basic with username "0" and the session token
    - accounts:        GET  /v2/ledger/account
    - vat_codes:       GET  /v2/ledger/vatType  (map Tripletex VAT types to SAF-T codes)
    - suppliers:       GET  /v2/supplier?organizationNumber=...
    - vouchers:        GET  /v2/ledger/voucher or /v2/ledger/posting filtered on supplier
    - post_voucher:    POST /v2/ledger/voucher, balanced against 2400 with the supplier

    Credentials come from environment variables, never from code:
    TRIPLETEX_CONSUMER_TOKEN, TRIPLETEX_EMPLOYEE_TOKEN, TRIPLETEX_BASE_URL.
    """

    def __init__(self, *args, **kwargs):
        raise NotImplementedError("TripletexLedger comes in the next stage, once a test account exists.")

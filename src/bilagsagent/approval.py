"""Human approval. This module is NOT exposed to the agent.

Only here can a draft become a posted voucher, and only:
- for the exact version the accountant looked at (stale approvals are refused),
- after any correction has been saved as a new version with a reason.

Corrections can also turn a manual-review case into a proposal: the accountant
fills in the lines, and the draft then waits for approval like any other.
"""

from __future__ import annotations

import json

from .db import to_ore
from .ledger import PostedLine, normalise_invoice_number
from .tools import App, ToolError, audited, check_invoice_total, load_invoice, missing_fields, validate_lines


def _pending(app: App, draft_id: int):
    row = app.conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if row is None:
        raise ToolError(f"Draft {draft_id} not found.")
    if row["status"] != "pending":
        raise ToolError(f"Draft {draft_id} is already {row['status']}.")
    return row


def _version(app: App, draft_id: int, version: int):
    return app.conn.execute("SELECT * FROM draft_versions WHERE draft_id = ? AND version = ?",
                            (draft_id, version)).fetchone()


def view(app: App, draft_id: int) -> dict:
    d = app.conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    if d is None:
        raise ToolError(f"Draft {draft_id} not found.")
    versions = app.conn.execute("SELECT * FROM draft_versions WHERE draft_id = ? ORDER BY version",
                                (draft_id,)).fetchall()
    return {**dict(d), "flags": json.loads(d["flags"]),
            "versions": [{**dict(v), "lines": json.loads(v["lines"])} for v in versions]}


@audited(writes=True, actor_field="approved_by")
def approve(app: App, draft_id: int, version: int, approved_by: str) -> dict:
    d = _pending(app, draft_id)
    if not approved_by.strip():
        raise ToolError("Say who is approving.")
    if d["kind"] != "proposal":
        raise ToolError("Only proposals can be approved. Correct the manual case with lines first.")
    if version != d["current_version"]:
        raise ToolError(f"Version {version} is out of date. The current version is {d['current_version']}. "
                        "Review it before approving.")
    if d["supplier_id"] is None:
        raise ToolError("The supplier must be registered before the invoice can be posted.")
    inv = load_invoice(app.conn, d["invoice_id"])
    missing = missing_fields(inv)
    if missing:
        raise ToolError(f"Cannot post: the invoice is missing {', '.join(missing)}. Get a corrected invoice.")
    check_invoice_total(inv)
    supplier = app.ledger.supplier_by_org_number(inv["supplier_org_number"])
    if (not supplier or supplier.id != d["supplier_id"] or inv["invoice_number"] != d["invoice_number"]
            or to_ore(inv["total"]) != d["total_ore"]):
        raise ToolError("Supplier, invoice number or total changed. Review the source and create a new draft.")
    # Re-check against the ledger at approval time: something may have been posted since the draft was made.
    norm = normalise_invoice_number(d["invoice_number"])
    if any(normalise_invoice_number(v.invoice_number) == norm for v in app.ledger.vouchers_for_supplier(d["supplier_id"])):
        raise ToolError(f"Cannot post: invoice number {d['invoice_number']} is already posted for this supplier.")
    # A manual duplicate report must not block the original proposal. If two
    # proposals exist, only the earliest pending one has priority.
    queued = app.conn.execute(
        "SELECT id FROM drafts WHERE supplier_id = ? AND invoice_number_norm = ? "
        "AND status = 'pending' AND kind = 'proposal' AND id < ? ORDER BY id LIMIT 1",
        (d["supplier_id"], norm, draft_id),
    ).fetchone()
    if queued:
        raise ToolError(f"Cannot post: an earlier proposal is pending in the queue (draft {queued['id']}).")
    v = _version(app, draft_id, version)
    lines = validate_lines(app.ledger, json.loads(v["lines"]), d["total_ore"])
    voucher_id = app.ledger.post_voucher(
        d["supplier_id"], d["invoice_number"], inv["invoice_date"], d["total_ore"],
        [PostedLine(ln["account"], ln["vat_code"], round(ln["amount"] * 100)) for ln in lines])
    app.conn.execute("UPDATE drafts SET status = 'approved', voucher_id = ? WHERE id = ?", (voucher_id, draft_id))
    result = {"draft_id": draft_id, "version": version, "voucher_id": voucher_id}
    return result


@audited(writes=True, actor_field="corrected_by")
def correct(app: App, draft_id: int, lines: list[dict], corrected_by: str, reason: str) -> dict:
    d = _pending(app, draft_id)
    if not corrected_by.strip() or not reason.strip():
        raise ToolError("A correction needs both who made it and why.")
    clean = validate_lines(app.ledger, lines, d["total_ore"])
    old = _version(app, draft_id, d["current_version"])
    new_version = d["current_version"] + 1
    app.conn.execute("INSERT INTO draft_versions (draft_id, version, lines, rationale, author, change_reason)"
                     " VALUES (?,?,?,?,?,?)",
                     (draft_id, new_version, json.dumps(clean, ensure_ascii=False), reason.strip(),
                      corrected_by.strip(), reason.strip()))
    app.conn.execute("UPDATE drafts SET current_version = ?, kind = 'proposal' WHERE id = ?", (new_version, draft_id))
    result = {"draft_id": draft_id, "version": new_version, "before": json.loads(old["lines"]), "after": clean}
    return result


@audited(writes=True, actor_field="rejected_by")
def reject(app: App, draft_id: int, rejected_by: str, reason: str) -> dict:
    _pending(app, draft_id)
    if not rejected_by.strip() or not reason.strip():
        raise ToolError("A rejection needs both who rejected it and why.")
    app.conn.execute("UPDATE drafts SET status = 'rejected' WHERE id = ?", (draft_id,))
    result = {"draft_id": draft_id, "rejected_by": rejected_by, "reason": reason}
    return result

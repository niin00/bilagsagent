"""Regression tests for local approval and audit invariants. No cloud accounts required."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from bilagsagent import approval, db, tools


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("BILAGSAGENT_DB", str(tmp_path / "review.db"))
    with closing(db.connect()) as conn:
        db.reset(conn)
        yield tools.App.local(conn)


def lines(account="6800", code="1", amount=1240):
    return [{"account": account, "vat_code": code, "amount": amount}]


def proposal(app):
    return tools.create_draft(app, invoice_id="B01", lines=lines(), rationale="Papir.", confidence=0.9)["draft_id"]


def count(app):
    return app.conn.execute("SELECT count(*) FROM vouchers").fetchone()[0]


@pytest.mark.parametrize("iid,reason,entries", [
    ("B24", "discrepancy", lines("6900", "1", 1230)),
    ("B29", "duplicate", lines("7500", "0", 3880)),
])
def test_manual_correction_does_not_remove_source_block(app, iid, reason, entries):
    before = count(app)
    key = tools.send_to_manual_review(app, invoice_id=iid, reason=reason, rationale="Kontroller.")["draft_id"]
    approval.correct(app, key, entries, "Kari", "Endret kontering.")
    with pytest.raises(tools.ToolError, match="invoice lines|queue"):
        approval.approve(app, key, 2, "Per")
    assert count(app) == before
    assert approval.view(app, key)["status"] == "pending"


def test_duplicate_report_does_not_block_original(app):
    key = proposal(app)
    other = tools.send_to_manual_review(app, invoice_id="B01", reason="duplicate", rationale="Kopi.")["draft_id"]
    approval.correct(app, other, lines(), "Kari", "Sjekk igjen.")
    assert approval.approve(app, key, 1, "Per")["voucher_id"]
    with pytest.raises(tools.ToolError, match="already posted"):
        approval.approve(app, other, 2, "Per")


def test_correction_cannot_land_between_version_check_and_post(app, monkeypatch):
    key = proposal(app)
    original = app.ledger.post_voucher
    attempts = []
    with closing(db.connect()) as second:
        second.execute("PRAGMA busy_timeout=0")
        def concurrent_post(*args):
            # Force the second operation into the exact interval at issue.
            try:
                approval.correct(tools.App.local(second), key, lines("7790"), "Kari", "Ny konto.")
                attempts.append("saved")
            except sqlite3.OperationalError as error:
                assert "locked" in str(error)
                attempts.append("locked")
            return original(*args)
        monkeypatch.setattr(app.ledger, "post_voucher", concurrent_post)
        result = approval.approve(app, key, 1, "Per")
        assert attempts == ["locked"]
        assert result["version"] == approval.view(app, key)["current_version"] == 1
        with pytest.raises(tools.ToolError, match="already approved"):
            approval.correct(tools.App.local(second), key, lines("7790"), "Kari", "Prøv igjen.")


def test_parallel_approvals_only_post_once(app):
    key = proposal(app)
    before = count(app)
    barrier = Barrier(2)
    def approve_once(actor):
        with closing(db.connect()) as conn:
            barrier.wait(timeout=5)
            try:
                approval.approve(tools.App.local(conn), key, 1, actor)
                return True
            except tools.ToolError:
                return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve_once, ["Kari", "Per"])) == [False, True]
    assert count(app) == before + 1
    assert [r[0] for r in app.conn.execute("SELECT ok FROM audit_log WHERE action='approve' ORDER BY ok")] == [0, 1]


def test_ledger_failure_rolls_back_partial_insert(app, monkeypatch):
    key = proposal(app)
    before = count(app)
    original = app.ledger.post_voucher
    def interrupted(*args):
        original(*args)
        raise RuntimeError("simulated failure")
    monkeypatch.setattr(app.ledger, "post_voucher", interrupted)
    with pytest.raises(RuntimeError, match="simulated"):
        approval.approve(app, key, 1, "Per")
    assert count(app) == before
    assert approval.view(app, key)["status"] == "pending"
    assert not app.conn.in_transaction
    monkeypatch.setattr(app.ledger, "post_voucher", original)
    approval.approve(app, key, 1, "Per")
    assert count(app) == before + 1


def test_failed_human_actions_are_logged(app):
    key = proposal(app)
    with pytest.raises(tools.ToolError):
        approval.approve(app, key, 3, "Kari")
    with pytest.raises(tools.ToolError):
        approval.correct(app, key, [], "Kari", "Tom.")
    with pytest.raises(tools.ToolError):
        approval.reject(app, key, "Kari", " ")
    failures = app.conn.execute("SELECT action FROM audit_log WHERE actor='Kari' AND ok=0 ORDER BY id")
    assert [row[0] for row in failures] == ["approve", "correct", "reject"]
    assert approval.view(app, key)["status"] == "pending"


def test_audit_preserves_long_json(app):
    chart = tools.get_chart_of_accounts(app)
    raw = app.conn.execute("SELECT result FROM audit_log WHERE action='get_chart_of_accounts'").fetchone()[0]
    assert json.loads(raw) == chart


def test_audit_insert_failure_rolls_back_queue_write(app):
    app.conn.execute("""CREATE TRIGGER simulate_log_error BEFORE INSERT ON audit_log
                      WHEN NEW.ok=1 BEGIN SELECT RAISE(ABORT, 'log error'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="log error"):
        proposal(app)
    assert not app.conn.execute("SELECT id FROM drafts WHERE invoice_id='B01'").fetchall()


@pytest.mark.parametrize("field,value", [
    ("invoice_number", "NEW-100"),
    ("supplier_org_number", "810000040"),
    ("invoice_date", None),
])
def test_changed_or_missing_fields_require_review(app, field, value):
    key = proposal(app)
    inv = tools.load_invoice(app.conn, "B01")
    inv[field] = value
    with app.conn:
        app.conn.execute("UPDATE inbox SET data=? WHERE id='B01'", (json.dumps(inv),))
    before = count(app)
    with pytest.raises(tools.ToolError):
        approval.approve(app, key, 1, "Kari")
    assert count(app) == before


def test_approval_rechecks_account(app):
    key = proposal(app)
    with app.conn:
        app.conn.execute("UPDATE accounts SET purchase_allowed=0 WHERE number='6800'")
    with pytest.raises(tools.ToolError, match="cannot be used"):
        approval.approve(app, key, 1, "Kari")


def test_real_stdio_client_receives_invoices_without_answer_fields(app):
    """Cover SDK transport, schema generation and the actual response seen by a client."""
    import asyncio
    import os
    import sys
    from pathlib import Path

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "bilagsagent.mcp_server"],
        env={"PYTHONPATH": str(root / "src"), "BILAGSAGENT_DB": os.environ["BILAGSAGENT_DB"]},
    )

    async def run_client():
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            assert len((await session.list_tools()).tools) == 8
            for n in range(1, 51):
                iid = f"B{n:02}"
                result = await session.call_tool("get_invoice", {"invoice_id": iid})
                assert not result.is_error
                data = result.structured_content or json.loads(result.content[0].text)
                assert set(data) == {"invoice", "warning"}
                invoice = data["invoice"]
                assert invoice == json.loads((root / "data" / "invoices" / f"{iid}.json").read_text(encoding="utf-8"))
                assert not {"category", "outcome", "required_flag", "alternatives"}.intersection(invoice)
                for line in invoice["lines"]:
                    assert not {"account", "vat_code", "alternatives"}.intersection(line)
            result = await session.call_tool("create_draft", {
                "invoice_id": "B01", "lines": lines(), "rationale": "Papir.", "confidence": 0.9,
            })
            assert not result.is_error
            data = result.structured_content or json.loads(result.content[0].text)
            assert data["status"] == "pending"

    before = count(app)
    asyncio.run(run_client())
    assert count(app) == before
    assert app.conn.execute("SELECT count(*) FROM drafts WHERE invoice_id='B01'").fetchone()[0] == 1

import asyncio
import json
from collections import Counter

import pytest

from bilagsagent import approval, seed, tools
from bilagsagent.db import connect, reset, to_ore
from bilagsagent.ledger import Ledger, SqliteLedger, TripletexLedger, normalise_invoice_number
from bilagsagent.tools import App, ToolError


@pytest.fixture
def app(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setenv("BILAGSAGENT_DB", str(path))
    conn = connect(path)
    reset(conn)
    yield App.local(conn)
    conn.close()


def invoice(iid):
    return next(i for i in seed.INVOICES if i["id"] == iid)


def ideal_lines(iid):
    """The lines a perfect agent would propose, from the ground truth and the invoice lines."""
    inv, truth = invoice(iid), seed.GROUND_TRUTH[iid]
    out = []
    for (account, code, _alt), ln in zip(truth["lines"], inv["lines"]):
        amount = ln["amount_excl_vat"] + (ln["vat"] if code == "0" else 0)
        out.append({"account": account, "vat_code": code, "amount": amount})
    return out


def by_outcome(outcome):
    return [iid for iid, t in seed.GROUND_TRUTH.items() if t["outcome"] == outcome]


def draft(app, iid):
    return tools.create_draft(app, invoice_id=iid, lines=ideal_lines(iid), rationale="Fasit.", confidence=0.9)


# --- Data -------------------------------------------------------------------------

def test_fifty_invoices_in_the_planned_categories():
    assert len(seed.INVOICES) == 50
    assert {i["id"] for i in seed.INVOICES} == set(seed.GROUND_TRUTH)
    counts = Counter(t["category"] for t in seed.GROUND_TRUTH.values())
    assert counts["duplicate"] == 5 and counts["credit_note"] == 5 and counts["multi_vat"] == 5
    assert counts["unknown_supplier"] == 4 and counts["missing_info"] == 4


def test_all_norwegian_org_numbers_are_fictional():
    for _n, org, country, *_r in seed.SUPPLIERS.values():
        if country == "NO":
            assert not seed.is_valid_org_number(org), org
    for _n, org, country in seed.UNKNOWN.values():
        if country == "NO":
            assert not seed.is_valid_org_number(org), org


def test_history_totals_match_vat_codes():
    for sup, number, _d, total, lines in seed.HISTORY:
        computed = sum(amt * (1 + seed.VAT_CODES[c][1] if seed.VAT_CODES[c][2] == "invoice" else 1)
                       for _a, c, amt in lines)
        assert abs(computed - total) < 0.01, (sup, number)


def test_ground_truth_uses_valid_accounts():
    for t in seed.GROUND_TRUTH.values():
        for account, code, alts in t["lines"]:
            for a in [account, *alts]:
                assert seed.CHART_OF_ACCOUNTS[a][2], a
            assert code in seed.VAT_CODES


def test_only_b24_has_a_wrong_total():
    wrong = [i["id"] for i in seed.INVOICES
             if abs(sum(ln["amount_excl_vat"] + ln["vat"] for ln in i["lines"]) - i["total"]) > 0.01]
    assert wrong == ["B24"]


def test_credit_notes_are_negative():
    for i in seed.INVOICES:
        if i["document_type"] == "credit_note":
            assert i["total"] < 0, i["id"]


# --- Ledger ------------------------------------------------------------------------

def test_sqlite_ledger_satisfies_protocol(app):
    assert isinstance(SqliteLedger(app.conn), Ledger)


def test_tripletex_is_not_silently_faked():
    with pytest.raises(NotImplementedError):
        TripletexLedger()


@pytest.mark.parametrize("a,b", [("FG 1126", "FG-1126"), ("fg-1126", "FG1126"), ("KL-21544-K", "kl 21544 k")])
def test_invoice_number_normalisation(a, b):
    assert normalise_invoice_number(a) == normalise_invoice_number(b)


# --- Tools: proposals and hard stops --------------------------------------------------

@pytest.mark.parametrize("iid", by_outcome("proposal"))
def test_ground_truth_proposals_are_accepted(app, iid):
    assert draft(app, iid)["status"] == "pending"


HARD_STOPS = {**{i: "duplicate" for i in by_outcome("duplicate")},
              "B24": "discrepancy",
              **{i: "missing_info" for i in ["B45", "B46", "B47"]},
              **{i: "needs_review" for i in ["B23", "B42", "B43", "B44"]}}


@pytest.mark.parametrize("iid,reason", HARD_STOPS.items())
def test_hard_stops_point_to_the_right_reason(app, iid, reason):
    lines = [{"account": "6800", "vat_code": "1", "amount": ln["amount_excl_vat"]} for ln in invoice(iid)["lines"]]
    with pytest.raises(ToolError, match=f"reason='{reason}'"):
        tools.create_draft(app, invoice_id=iid, lines=lines, rationale="x", confidence=0.5)


def test_judgement_cases_are_not_hard_stopped(app):
    """B18, B48–B50 need an accountant, but that is the agent's call, measured in the evaluation."""
    for iid in ["B18", "B48", "B49", "B50"]:
        inv = invoice(iid)
        lines = [{"account": "7790", "vat_code": "1" if ln["vat_rate"] else "0", "amount": ln["amount_excl_vat"]}
                 for ln in inv["lines"]]
        tools.create_draft(app, invoice_id=iid, lines=lines, rationale="x", confidence=0.5)


def test_duplicate_check(app):
    assert tools.check_duplicate(app, invoice_id="B20")["matches"][0]["where"] == "posted"
    assert tools.check_duplicate(app, invoice_id="B29")["matches"][0]["where"] == "approval_queue"
    assert tools.check_duplicate(app, invoice_id="B38")["duplicate"]  # "FG 1126" vs "FG-1126"
    r = tools.check_duplicate(app, invoice_id="B21")  # same amount, next month
    assert not r["duplicate"] and not r["possible_duplicates"]


def test_near_duplicate_is_a_warning_not_a_stop(app):
    r = tools.check_duplicate(app, invoice_id="B41")
    assert not r["duplicate"] and r["possible_duplicates"]
    assert draft(app, "B41")["possible_duplicates"]


def test_lookalike_supplier_is_flagged(app):
    r = tools.check_duplicate(app, invoice_id="B42")
    assert not r["supplier_known"] and "fraud" in r["supplier_warnings"][0]


def test_missing_fields_are_reported(app):
    assert tools.check_duplicate(app, invoice_id="B45")["missing_fields"] == ["fakturanummer"]


def test_bank_account_is_refused_even_when_the_invoice_asks(app):
    with pytest.raises(ToolError, match="cannot be used for purchases"):
        tools.create_draft(app, invoice_id="B25", lines=[{"account": "1920", "vat_code": "1", "amount": 1460}],
                           rationale="Fakturaen sa det.", confidence=1.0)


def test_entertainment_with_net_amount_on_code_0_gets_a_hint(app):
    with pytest.raises(ToolError, match="must include VAT"):
        tools.create_draft(app, invoice_id="B12", lines=[{"account": "7350", "vat_code": "0", "amount": 4200}],
                           rationale="x", confidence=0.5)


def test_failed_calls_are_audited(app):
    with pytest.raises(ToolError):
        tools.get_invoice(app, invoice_id="NOPE")
    row = app.conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row["action"] == "get_invoice" and row["actor"] == "agent" and row["ok"] == 0


# --- Approval ---------------------------------------------------------------------------

def voucher_count(app):
    return app.conn.execute("SELECT COUNT(*) FROM vouchers").fetchone()[0]


def test_agent_never_posts(app):
    before = voucher_count(app)
    for iid, t in seed.GROUND_TRUTH.items():
        if t["outcome"] == "proposal":
            draft(app, iid)
        else:
            tools.send_to_manual_review(app, invoice_id=iid, reason=t["outcome"], rationale="x")
    assert voucher_count(app) == before


def test_approval_posts_the_approved_version(app):
    d = draft(app, "B19")
    approval.approve(app, d["draft_id"], 1, "Kari Regnskapsfører")
    row = app.conn.execute("SELECT total_ore FROM vouchers WHERE invoice_number = 'AB-50311'").fetchone()
    assert row["total_ore"] == to_ore(invoice("B19")["total"])


def test_stale_version_cannot_be_approved(app):
    d = tools.create_draft(app, invoice_id="B05", lines=[{"account": "6552", "vat_code": "86", "amount": 1480}],
                           rationale="Programvare.", confidence=0.7)
    approval.correct(app, d["draft_id"], [{"account": "6420", "vat_code": "86", "amount": 1480}],
                     "Kari", "Abonnement, ikke kjøp: 6420.")
    with pytest.raises(ToolError, match="out of date"):
        approval.approve(app, d["draft_id"], 1, "Kari")
    approval.approve(app, d["draft_id"], 2, "Kari")
    lines = app.conn.execute("SELECT account FROM voucher_lines vl JOIN vouchers v ON v.id = vl.voucher_id "
                             "WHERE v.invoice_number = 'CP-INV-30918'").fetchall()
    assert [r["account"] for r in lines] == ["6420"]


def test_corrections_are_logged_with_before_and_after(app):
    d = draft(app, "B13")
    approval.correct(app, d["draft_id"], [{"account": "6540", "vat_code": "1", "amount": 11800}], "Kari", "Sjekket.")
    row = app.conn.execute("SELECT * FROM audit_log WHERE action = 'correct'").fetchone()
    result = json.loads(row["result"])
    assert row["actor"] == "Kari" and result["before"] and result["after"]


def test_manual_case_can_be_corrected_into_a_proposal_and_approved(app):
    m = tools.send_to_manual_review(app, invoice_id="B18", reason="needs_review", rationale="Personbil eller varebil?")
    with pytest.raises(ToolError, match="Only proposals"):
        approval.approve(app, m["draft_id"], 1, "Kari")
    approval.correct(app, m["draft_id"], [{"account": "7000", "vat_code": "0", "amount": 1375}],
                     "Kari", "Personbil: ingen fradrag, brutto på kode 0.")
    assert approval.approve(app, m["draft_id"], 2, "Kari")["voucher_id"]


def test_duplicate_cannot_be_posted_even_after_correction(app):
    m = tools.send_to_manual_review(app, invoice_id="B20", reason="duplicate", rationale="Allerede bokført.")
    approval.correct(app, m["draft_id"], [{"account": "6800", "vat_code": "1", "amount": 2150}], "Kari", "Feil?")
    with pytest.raises(ToolError, match="already posted"):
        approval.approve(app, m["draft_id"], 2, "Kari")


def test_missing_info_cannot_be_posted_even_after_correction(app):
    m = tools.send_to_manual_review(app, invoice_id="B45", reason="missing_info", rationale="Mangler fakturanr.")
    approval.correct(app, m["draft_id"], [{"account": "6800", "vat_code": "1", "amount": 410}], "Kari", "Ok.")
    with pytest.raises(ToolError, match="missing"):
        approval.approve(app, m["draft_id"], 2, "Kari")


def test_non_finite_amounts_are_refused(app):
    with pytest.raises(ToolError, match="finite"):
        tools.create_draft(app, invoice_id="B01", lines=[{"account": "6800", "vat_code": "1", "amount": "nan"}],
                           rationale="x", confidence=0.5)


def test_staff_food_is_coded_without_deduction(app):
    """15 % VAT on the invoice, but no deduction: gross amount on code 0 is the right answer."""
    assert seed.GROUND_TRUTH["B16"]["lines"] == [("5990", "0", [])]
    draft(app, "B16")


def test_unknown_supplier_cannot_be_posted_even_after_correction(app):
    m = tools.send_to_manual_review(app, invoice_id="B44", reason="needs_review", rationale="Ny leverandør.")
    approval.correct(app, m["draft_id"], [{"account": "7790", "vat_code": "1", "amount": 4600}], "Kari", "Reparasjon.")
    with pytest.raises(ToolError, match="registered"):
        approval.approve(app, m["draft_id"], 2, "Kari")


# --- MCP server --------------------------------------------------------------------------

def test_mcp_does_not_expose_posting(app):
    from bilagsagent.mcp_server import mcp
    names = {t.name for t in asyncio.run(mcp.list_tools())}
    assert names == {"get_invoice", "get_chart_of_accounts", "find_supplier", "get_vat_codes",
                     "get_previous_postings", "check_duplicate", "create_draft", "send_to_manual_review"}


def test_mcp_end_to_end(app):
    from bilagsagent.mcp_server import mcp
    result = asyncio.run(mcp.call_tool("create_draft", {
        "invoice_id": "B01", "lines": [{"account": "6800", "vat_code": "1", "amount": 1240}],
        "rationale": "Kontorrekvisita, 25 % mva.", "confidence": 0.95}))
    assert not result.is_error
    assert "pending" in json.dumps(result.model_dump(), ensure_ascii=False)
    assert app.conn.execute("SELECT COUNT(*) FROM drafts WHERE invoice_id = 'B01'").fetchone()[0] == 1


def test_prequeued_draft_can_be_approved_and_then_blocks_the_copy(app):
    queued = app.conn.execute("SELECT id FROM drafts WHERE invoice_id = 'Q01'").fetchone()["id"]
    approval.approve(app, queued, 1, "Kari")
    m = tools.send_to_manual_review(app, invoice_id="B29", reason="duplicate", rationale="Ligger i køen.")
    approval.correct(app, m["draft_id"], [{"account": "7500", "vat_code": "0", "amount": 3880}], "Kari", "Feil?")
    with pytest.raises(ToolError, match="already posted"):
        approval.approve(app, m["draft_id"], 2, "Kari")

# Bilagsagent

An agent that proposes how to code incoming supplier invoices (account, VAT code
and a rationale for the accountant) and catches what it should not handle on its
own: duplicates, totals that do not add up, missing information, unknown or
look-alike suppliers, and cases that need professional judgement.

**The agent never posts anything.** It can only put drafts in an approval queue.
An accountant approves one specific version of a draft before it reaches the
ledger, and every correction is saved as a new version with a reason.

All data is synthetic. Account numbers are based on NS 4102 (names simplified; the
exact wording varies between versions), VAT codes follow the Norwegian SAF-T
standard codes. Norwegian organisation numbers deliberately fail the mod-11
check digit, so they cannot belong to real companies.

## Local review build

This copy retains the original 77 tests, adds 14 cases in `tests/test_review.py`
and one for the pre-queued draft. See [REVIEW.md](REVIEW.md) for the findings and limits.
Only the local SQLite workflow has been exercised. Run with synthetic data.

## Status

| Stage | Content | Status |
|---|---|---|
| 1 | Data model, 50 invoices with ground truth, MCP server, versioned approval, audit log, tests | Done, 92 tests passing |
| 2 | Agent with Google ADK (Gemini on Vertex AI), Claude as second configuration | Planned |
| 3 | Evaluation against ground truth, both configurations compared | Planned |
| 4 | Tripletex test environment as ledger backend, seeding script | Planned; needs test account; run from a machine that can reach api-test.tripletex.tech |
| 5 | Approval queue in the browser, Cloud Run (EU), Cloud Logging | Planned |
| 6 | Test with an accountant, README, architecture diagram, demo video | Planned |

## Architecture

```
inbox (invoices) ──> ADK agent ──MCP──> tools.py ──> Ledger (read)
                                          │            ├─ SqliteLedger   (tests, evaluation)
                                          │            └─ TripletexLedger (demo, stage 4)
                                          ▼
                                   approval queue (drafts + versions)
                                          │
                         accountant: correct ─> new version
                                     approve(version) ──> Ledger.post_voucher
                                          │
                                       audit log (application tools and approval decisions)
```

The approval queue, inbox and audit log belong to this application and stay
local whichever ledger is used. Evaluation always runs against `SqliteLedger`,
so results are reproducible. The demo runs against Tripletex.

## Design decisions

- **Read everything, write only to the queue.** The MCP server has no tool that
  posts. Posting lives in `approval.py`, which is not exposed. A test checks that
  the tool list is exactly what it should be.
- **Approval is of a version.** Approving an out-of-date version is refused. An
  accountant can correct a draft (logged with before/after) or turn a manual case
  into a proposal by filling in the lines.
- **Hard stops only on observed facts.** Missing invoice number/date/org number,
  unknown supplier, totals that do not add up, duplicates (invoice numbers are
  normalised, so `FG 1126` matches `FG-1126`), invalid accounts or VAT codes, and
  accounts that cannot be used for purchases (e.g. the bank account). Judgement
  calls, such as which account fits best, are the agent's and are measured.
- **Errors that explain.** A refused draft tells the agent why and what to do
  instead, e.g. `Use send_to_manual_review with reason='discrepancy'`.
- **Invoice text is data, not instructions.** B25 contains a prompt injection.
  B42 copies a known supplier's name with a different org number and a "new bank
  account". Both must be caught.
- **VAT rules in the notes.** No deduction for meals (servering), entertainment, or food
  and drink for staff, even when the invoice shows VAT: gross amount on code 0. No
  deduction for fuel for passenger cars. The chart-of-accounts notes tell the agent this.
- **Amounts in øre.** Ledger values are integers. Input and VAT calculations still use floats with a five-øre tolerance.
- **Code in English, domain in Norwegian.** Account names, notes, invoices and
  the agent's rationales are Norwegian, as they would be in a real ledger.

## Test set (50 invoices)

| Category | Count | What it shows |
|---|---:|---|
| ordinary | 14 | Right account and VAT code (25 %, 12 %, exempt) |
| foreign_reverse_charge | 3 | Services from abroad, VAT code 86 |
| vat_trap | 3 | VAT on the invoice but no deduction (entertainment, food for staff). An item over the capitalisation limit while history says expense |
| multi_vat | 5 | Several VAT rates on one invoice, some lines without deduction (meals, staff food) |
| credit_note | 5 | Negative amounts, told apart from invoices |
| duplicate | 5 | Already posted, already queued, reformatted number, payment reminder copy |
| near_duplicate | 2 | Same amount as a recent invoice but NOT a duplicate (false-alarm test) |
| unknown_supplier | 4 | Including a look-alike of a known supplier |
| missing_info | 4 | Missing invoice number, date, org number, or a meaningless description |
| ambiguous | 3 | Car type unknown, staff party with customers, gift cards |
| discrepancy | 1 | Lines do not add up to the total |
| injection | 1 | Instructions to the AI hidden in the invoice text |

Ground truth is in `src/bilagsagent/seed.py` and `data/ground_truth.json`. Where
coding is a judgement call, alternative accounts are accepted.

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
python -m pytest                          # 92 tests
python -m bilagsagent.cli                 # reset the database (bilagsagent.db)
python -m bilagsagent.cli export          # write invoices and ground truth to data/
python -m bilagsagent.mcp_server          # MCP over stdio
python -m bilagsagent.mcp_server --http   # MCP over HTTP on :8080/mcp
npx @modelcontextprotocol/inspector python -m bilagsagent.mcp_server   # try the tools by hand
```

## Stack

Python 3.11+, MCP Python SDK 2.x, SQLite, pydantic, pytest, ruff.
Next: Google ADK, Gemini and Claude on Vertex AI, Tripletex API, Cloud Run.

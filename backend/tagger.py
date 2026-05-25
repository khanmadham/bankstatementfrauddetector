"""
tagger.py — Autotag engine for bank statement analysis.
Produces:
  - Transaction-level tags: per-row list of tag strings
  - Account-level tags: summary tags for the whole statement
"""

import re
import statistics
from datetime import datetime, timedelta
from typing import Optional


# ── Keyword sets for transaction description matching ─────────────────────────
LOAN_KEYWORDS = re.compile(
    r"\b(loan|disburs|emi|nbfc|fintech|credit facilit|term loan|working capital)\b",
    re.IGNORECASE,
)
CASH_WITHDRAWAL_KEYWORDS = re.compile(
    r"\b(atm|cash wdl|cash withdrawal|cdm|atw|withdraw)\b",
    re.IGNORECASE,
)
CASH_DEPOSIT_KEYWORDS = re.compile(
    r"\b(cash dep|cash deposit|cdp|cash)\b",
    re.IGNORECASE,
)
SALARY_DESC_KEYWORDS = re.compile(
    r"\b(salary|sal|payroll|stipend|remuneration|ctc)\b",
    re.IGNORECASE,
)
SELF_TRANSFER_KEYWORDS = re.compile(
    r"\b(self|own account|neft self|imps self|sweep)\b",
    re.IGNORECASE,
)


def tag_transactions(
    transactions: list[dict],
    metrics: dict,
    loan_date: Optional[datetime] = None,
    flagged_indices: Optional[set[int]] = None,
) -> list[dict]:
    """
    Apply per-transaction tags. Returns list of tagged transaction dicts:
    {index, date_str, description, credit, debit, balance, tags: [str]}

    Args:
        transactions: parsed tx list from parser.py
        metrics: computed metrics dict from metrics.py
        loan_date: optional loan application date
        flagged_indices: set of indices already flagged by rules (for duplicate/future/etc.)
    """
    if not transactions:
        return []

    flagged_indices = flagged_indices or set()
    avg_monthly_credit = metrics.get("avg_monthly_credit") or 1.0
    avg_monthly_debit = metrics.get("avg_monthly_debit") or 1.0
    avg_balance = metrics.get("avg_monthly_balance") or 1.0
    today = datetime.now().date()

    # ── Pre-compute round-trip pairs ──────────────────────────────────────────
    round_trip_indices = _find_round_trip_indices(transactions, loan_date)

    # ── Pre-compute recurring transactions ────────────────────────────────────
    salary_indices = _find_salary_indices(transactions)
    recurring_debit_indices = _find_recurring_debit_indices(transactions)

    # ── Pre-compute duplicate pairs ───────────────────────────────────────────
    duplicate_indices = _find_duplicate_indices(transactions)

    tagged = []
    for i, tx in enumerate(transactions):
        tags = []
        credit = tx.get("credit") or 0.0
        debit = tx.get("debit") or 0.0
        balance = tx.get("balance") or 0.0
        desc = tx.get("description") or ""
        dt = tx.get("date")

        # Large credit / debit
        if credit > 2 * avg_monthly_credit:
            tags.append("#large-credit")
        if debit > 2 * avg_monthly_debit:
            tags.append("#large-debit")

        # Round number
        amount = credit or debit
        if amount > 0 and amount % 1000 == 0:
            tags.append("#round-number")

        # Description-based tags
        if LOAN_KEYWORDS.search(desc):
            tags.append("#loan-related")
        if CASH_WITHDRAWAL_KEYWORDS.search(desc):
            tags.append("#cash-withdrawal")
        elif CASH_DEPOSIT_KEYWORDS.search(desc):
            tags.append("#cash-deposit")
        if SELF_TRANSFER_KEYWORDS.search(desc):
            tags.append("#self-transfer")

        # Salary (description match OR recurring pattern)
        if SALARY_DESC_KEYWORDS.search(desc) or i in salary_indices:
            tags.append("#salary")

        # Recurring debit (EMI, subscription etc.)
        if i in recurring_debit_indices and "#salary" not in tags:
            tags.append("#recurring-payment")

        # Duplicate
        if i in duplicate_indices:
            tags.append("#duplicate")

        # Future dated
        if dt and dt.date() > today:
            tags.append("#future-dated")

        # Pre-loan inflow (large credit within 60 days before loan date)
        if loan_date and dt and credit >= 50_000:
            window_start = loan_date - timedelta(days=60)
            if window_start <= dt <= loan_date:
                tags.append("#pre-loan-inflow")

        # Round trip
        if i in round_trip_indices:
            tags.append("#round-trip")

        # Balance spike (>3× average balance)
        if avg_balance > 0 and balance > 3 * avg_balance:
            tags.append("#balance-spike")

        tagged.append({
            "index": i,
            "date_str": tx.get("date_str", ""),
            "description": desc,
            "credit": credit if credit else None,
            "debit": debit if debit else None,
            "balance": balance if balance else None,
            "tags": tags,
        })

    return tagged


def tag_account(
    tagged_transactions: list[dict],
    score: int,
    metrics: dict,
    round_trip_fired: bool,
) -> list[str]:
    """
    Compute account-level tags for the whole statement.
    Returns sorted list of tag strings.
    """
    account_tags = []

    # Risk level
    if score >= 60:
        account_tags.append("#high-risk")
    elif score >= 30:
        account_tags.append("#medium-risk")
    else:
        account_tags.append("#low-risk")

    # Income stability
    monthly_std = metrics.get("monthly_income_std") or 0.0
    monthly_mean = metrics.get("monthly_income_mean") or 1.0
    cv = monthly_std / monthly_mean if monthly_mean > 0 else 0.0
    if cv >= 0.20:
        account_tags.append("#irregular-income")
    else:
        account_tags.append("#stable-income")

    # Pre-loan inflation (round-trip + pre-loan-inflow combo)
    tx_tags_flat = [tag for tx in tagged_transactions for tag in tx["tags"]]
    has_pre_loan_inflow = "#pre-loan-inflow" in tx_tags_flat
    has_round_trip = "#round-trip" in tx_tags_flat
    if has_pre_loan_inflow and has_round_trip:
        account_tags.append("#pre-loan-inflation")

    # High cash activity
    total_txns = len(tagged_transactions)
    cash_txns = sum(
        1 for tx in tagged_transactions
        if "#cash-withdrawal" in tx["tags"] or "#cash-deposit" in tx["tags"]
    )
    if total_txns > 0 and cash_txns / total_txns > 0.30:
        account_tags.append("#high-cash-activity")

    # Specific detections
    if round_trip_fired:
        account_tags.append("#round-trip-detected")
    if "#balance-spike" in tx_tags_flat:
        account_tags.append("#balance-spike-detected")
    if any("#salary" in tx["tags"] for tx in tagged_transactions):
        account_tags.append("#salary-detected")

    return sorted(account_tags)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _find_round_trip_indices(transactions: list[dict], loan_date: Optional[datetime]) -> set[int]:
    """
    Find transaction indices involved in round-trip patterns:
    credit matched by similar debit (±10%) within 30 days.
    Only flag credits ≥ ₹50K.
    """
    THRESHOLD = 50_000
    TOLERANCE = 0.10
    WINDOW = timedelta(days=30)
    indices = set()

    for i, tx_a in enumerate(transactions):
        credit = tx_a.get("credit") or 0
        dt_a = tx_a.get("date")
        if credit < THRESHOLD or dt_a is None:
            continue

        # If loan_date provided, only flag pre-loan credits
        if loan_date and dt_a > loan_date:
            continue

        for j, tx_b in enumerate(transactions):
            if i == j:
                continue
            debit = tx_b.get("debit") or 0
            dt_b = tx_b.get("date")
            if debit == 0 or dt_b is None:
                continue
            if dt_a < dt_b <= dt_a + WINDOW:
                if abs(debit - credit) / credit <= TOLERANCE:
                    indices.add(i)
                    indices.add(j)

    return indices


def _find_salary_indices(transactions: list[dict]) -> set[int]:
    """
    Identify recurring monthly credits of similar amounts (±10%) as salary.
    Need at least 2 such months.
    """
    from collections import defaultdict
    # Group credits by approximate amount bucket (round to nearest 500)
    buckets: dict[int, list[int]] = defaultdict(list)
    for i, tx in enumerate(transactions):
        credit = tx.get("credit") or 0
        dt = tx.get("date")
        if credit >= 5000 and dt:
            bucket = round(credit / 500) * 500
            buckets[bucket].append(i)

    salary_indices = set()
    for bucket, indices in buckets.items():
        # Check they span multiple distinct months
        months = set()
        for idx in indices:
            dt = transactions[idx].get("date")
            if dt:
                months.add(dt.strftime("%Y-%m"))
        if len(months) >= 2:
            salary_indices.update(indices)

    return salary_indices


def _find_recurring_debit_indices(transactions: list[dict]) -> set[int]:
    """
    Identify debits that recur at least 3 times across different months
    with same approximate amount (±10%).
    """
    from collections import defaultdict
    buckets: dict[int, list[int]] = defaultdict(list)
    for i, tx in enumerate(transactions):
        debit = tx.get("debit") or 0
        dt = tx.get("date")
        if debit >= 100 and dt:
            bucket = round(debit / 100) * 100
            buckets[bucket].append(i)

    recurring = set()
    for bucket, indices in buckets.items():
        months = set()
        for idx in indices:
            dt = transactions[idx].get("date")
            if dt:
                months.add(dt.strftime("%Y-%m"))
        if len(months) >= 3:
            recurring.update(indices)

    return recurring


def _find_duplicate_indices(transactions: list[dict]) -> set[int]:
    """Find transaction indices that share exact same date + amount."""
    from collections import defaultdict
    seen: dict[tuple, list[int]] = defaultdict(list)
    for i, tx in enumerate(transactions):
        key = (tx.get("date_str", ""), tx.get("debit"), tx.get("credit"))
        if key[1] is not None or key[2] is not None:
            seen[key].append(i)

    indices = set()
    for key, group in seen.items():
        if len(group) > 1:
            indices.update(group)
    return indices

"""
rules.py — India-specific MSME fraud detection rules for FlexiLoans.

13 rules total:
  Kept:    BALANCE_MATH, FUTURE_DATE, DUPLICATE_TXN, ROUND_TRIP
  New:     SUDDEN_ACTIVATION, CLOSING_BALANCE_INFLATION, CASH_CYCLING,
           GST_TURNOVER_MISMATCH, SALARY_STRUCTURING, VENDOR_SELF_TRANSFER,
           EMI_GHOST
  Added:   RAPID_FUND_EXTRACTION, NEGATIVE_BALANCE
  Dropped: FONT_MISMATCH, ROUND_NUMBER_CLUSTER, METADATA_MISMATCH
           (gameable, too generic for MSME context)

Score thresholds:
  < 25  → PASS    (auto-approved, no Claude needed)
  25–70 → REVIEW  (Claude generates explanation + benchmark)
  > 70  → REJECT  (auto-rejected, rules self-explanatory)
"""

import re
import statistics
from datetime import datetime, timedelta
from dataclasses import dataclass, field
from collections import defaultdict
from typing import Optional


@dataclass
class RuleFinding:
    rule_id: str
    fired: bool
    weight: int
    detail: str
    flagged_transactions: list[int] = field(default_factory=list)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _group_by_month(transactions: list[dict]) -> dict[str, list[dict]]:
    """Group transactions by YYYY-MM string."""
    groups: dict[str, list[dict]] = defaultdict(list)
    for tx in transactions:
        dt = tx.get("date")
        if dt:
            groups[dt.strftime("%Y-%m")].append(tx)
    return groups


def _sorted_months(month_groups: dict[str, list]) -> list[str]:
    return sorted(month_groups.keys())


CASH_DEP_RE = re.compile(
    r"\b(cash\s*dep|cdp|cash\s*deposit|cash\s*cr)\b", re.IGNORECASE
)
CASH_WDL_RE = re.compile(
    r"\b(atm|cash\s*wdl|cash\s*withdrawal|cdm|atw|withdraw|cash\s*dr)\b", re.IGNORECASE
)
GST_RE = re.compile(
    r"\b([0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1})\b"
)


# ─────────────────────────────────────────────────────────────────────────────
# Rule 1: BALANCE_MATH  (kept unchanged)
# ─────────────────────────────────────────────────────────────────────────────
def rule_balance_math(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 35
    discrepancies = []
    for i in range(1, len(transactions)):
        prev, curr = transactions[i - 1], transactions[i]
        pb = prev.get("balance")
        cb = curr.get("balance")
        dr = curr.get("debit") or 0.0
        cr = curr.get("credit") or 0.0
        if pb is None or cb is None:
            continue
        if abs((pb - dr + cr) - cb) > 1.0:
            discrepancies.append(i)

    if discrepancies:
        return RuleFinding(
            rule_id="BALANCE_MATH", fired=True, weight=WEIGHT,
            detail=f"{len(discrepancies)} balance discrepanc{'ies' if len(discrepancies)!=1 else 'y'} — "
                   f"running balance arithmetic doesn't add up",
            flagged_transactions=discrepancies,
        )
    return RuleFinding(rule_id="BALANCE_MATH", fired=False, weight=WEIGHT,
                       detail="Running balance checks out")


# ─────────────────────────────────────────────────────────────────────────────
# Rule 2: FUTURE_DATE  (kept unchanged)
# ─────────────────────────────────────────────────────────────────────────────
def rule_future_date(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 30
    today = datetime.now().date()
    flagged = [i for i, tx in enumerate(transactions)
               if tx.get("date") and tx["date"].date() > today]
    if flagged:
        return RuleFinding(
            rule_id="FUTURE_DATE", fired=True, weight=WEIGHT,
            detail=f"{len(flagged)} future-dated transaction(s) — impossible on a legitimate statement",
            flagged_transactions=flagged,
        )
    return RuleFinding(rule_id="FUTURE_DATE", fired=False, weight=WEIGHT,
                       detail="No future-dated transactions")


# ─────────────────────────────────────────────────────────────────────────────
# Rule 3: DUPLICATE_TXN  (kept)
# ─────────────────────────────────────────────────────────────────────────────
def rule_duplicate_txn(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 20
    seen: dict[tuple, list[int]] = defaultdict(list)
    for i, tx in enumerate(transactions):
        key = (tx.get("date_str", ""), tx.get("debit"), tx.get("credit"))
        if key[1] is not None or key[2] is not None:
            seen[key].append(i)

    flagged, dup_count = [], 0
    for key, indices in seen.items():
        if len(indices) > 1:
            flagged.extend(indices)
            dup_count += 1

    if flagged:
        return RuleFinding(
            rule_id="DUPLICATE_TXN", fired=True, weight=WEIGHT,
            detail=f"{dup_count} duplicate transaction group(s) — same amount on same date",
            flagged_transactions=list(set(flagged)),
        )
    return RuleFinding(rule_id="DUPLICATE_TXN", fired=False, weight=WEIGHT,
                       detail="No duplicate transactions")


# ─────────────────────────────────────────────────────────────────────────────
# Rule 4: SUDDEN_ACTIVATION (weight 30)
# Account nearly dormant in months 1-2 but high activity in months 5-6.
# Classic manufactured statement window — account activated just to create history.
# ─────────────────────────────────────────────────────────────────────────────
def rule_sudden_activation(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 30
    groups = _group_by_month(transactions)
    months = _sorted_months(groups)

    if len(months) < 5:
        return RuleFinding(rule_id="SUDDEN_ACTIVATION", fired=False, weight=WEIGHT,
                           detail="Statement too short to evaluate activation pattern (<5 months)")

    early_months = months[:2]
    late_months  = months[-2:]

    early_count = sum(len(groups[m]) for m in early_months)
    late_count  = sum(len(groups[m]) for m in late_months)

    # Fire if early period has <5 transactions AND late period is 4× more active
    if early_count < 5 and late_count >= 4 * max(early_count, 1):
        return RuleFinding(
            rule_id="SUDDEN_ACTIVATION", fired=True, weight=WEIGHT,
            detail=f"Only {early_count} transaction(s) in months 1–2 vs "
                   f"{late_count} in months 5–6 — account appears activated for this application",
        )
    return RuleFinding(
        rule_id="SUDDEN_ACTIVATION", fired=False, weight=WEIGHT,
        detail=f"Activity consistent across statement period "
               f"({early_count} early-period vs {late_count} late-period transactions)",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 5: CLOSING_BALANCE_INFLATION (weight 35)
# Average balance in last 3 weeks > 3× average balance for rest of period.
# Window-dressing to show a healthy closing balance to the lender.
# ─────────────────────────────────────────────────────────────────────────────
def rule_closing_balance_inflation(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 35
    dated = [(tx["date"], tx["balance"])
             for tx in transactions
             if tx.get("date") and tx.get("balance") is not None]

    if len(dated) < 10:
        return RuleFinding(rule_id="CLOSING_BALANCE_INFLATION", fired=False, weight=WEIGHT,
                           detail="Insufficient dated transactions to evaluate balance trend")

    max_date = max(d for d, _ in dated)
    cutoff   = max_date - timedelta(days=21)

    recent_bals = [b for d, b in dated if d > cutoff]
    older_bals  = [b for d, b in dated if d <= cutoff]

    if not older_bals or not recent_bals:
        return RuleFinding(rule_id="CLOSING_BALANCE_INFLATION", fired=False, weight=WEIGHT,
                           detail="Cannot split statement into recent vs older windows")

    avg_recent = statistics.mean(recent_bals)
    avg_older  = statistics.mean(older_bals)

    if avg_older > 0 and avg_recent > 3 * avg_older:
        ratio = avg_recent / avg_older
        return RuleFinding(
            rule_id="CLOSING_BALANCE_INFLATION", fired=True, weight=WEIGHT,
            detail=f"Avg balance last 3 weeks (₹{avg_recent:,.0f}) is "
                   f"{ratio:.1f}× the earlier period avg (₹{avg_older:,.0f}) — "
                   f"closing balance appears artificially inflated",
        )
    return RuleFinding(
        rule_id="CLOSING_BALANCE_INFLATION", fired=False, weight=WEIGHT,
        detail=f"Balance levels consistent — recent avg ₹{avg_recent:,.0f} vs earlier ₹{avg_older:,.0f}",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 6: CASH_CYCLING (weight 40)
# Cash deposit >₹50K followed by cash withdrawal of similar amount within 7 days.
# Must occur more than once. Indicates manufactured cash turnover.
# ─────────────────────────────────────────────────────────────────────────────
def rule_cash_cycling(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 40
    THRESHOLD    = 50_000
    TOLERANCE    = 0.20   # ±20%
    WINDOW_DAYS  = 7
    MIN_CYCLES   = 2

    # Identify cash deposits and cash withdrawals
    cash_deps = [
        (i, tx["date"], tx["credit"])
        for i, tx in enumerate(transactions)
        if (tx.get("credit") or 0) >= THRESHOLD
        and tx.get("date")
        and CASH_DEP_RE.search(tx.get("description", ""))
    ]
    cash_wdls = [
        (j, tx["date"], tx["debit"])
        for j, tx in enumerate(transactions)
        if (tx.get("debit") or 0) >= THRESHOLD
        and tx.get("date")
        and CASH_WDL_RE.search(tx.get("description", ""))
    ]

    cycles, flagged = [], set()
    for ci, cd, ca in cash_deps:
        window_end = cd + timedelta(days=WINDOW_DAYS)
        for wi, wd, wa in cash_wdls:
            if cd < wd <= window_end:
                if abs(wa - ca) / ca <= TOLERANCE:
                    cycles.append((ci, wi, ca, cd, wa, wd))
                    flagged.update([ci, wi])

    if len(cycles) >= MIN_CYCLES:
        examples = "; ".join(
            f"₹{ca:,.0f} deposited {cd.strftime('%d %b')}, "
            f"₹{wa:,.0f} withdrawn {wd.strftime('%d %b')}"
            for _, _, ca, cd, wa, wd in cycles[:2]
        )
        return RuleFinding(
            rule_id="CASH_CYCLING", fired=True, weight=WEIGHT,
            detail=f"{len(cycles)} cash deposit→withdrawal cycle(s) detected: {examples}",
            flagged_transactions=list(flagged),
        )
    return RuleFinding(
        rule_id="CASH_CYCLING", fired=False, weight=WEIGHT,
        detail=f"No cash cycling pattern (found {len(cycles)} cycle, need ≥{MIN_CYCLES})",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 7: GST_TURNOVER_MISMATCH (weight 35)
# GST number appears in narrations → business is GST-registered.
# GST registration is mandatory above ₹40L turnover in most states.
# If implied annual turnover (avg_monthly_credit × 12) is below ₹20L,
# the account seems too small for formal registration — possible shell activity.
# ─────────────────────────────────────────────────────────────────────────────
def rule_gst_turnover_mismatch(
    transactions: list[dict],
    raw_text: str = "",
) -> RuleFinding:
    WEIGHT = 35
    GST_MIN_TURNOVER = 20_00_000   # ₹20L — below this, GST registration is suspicious
    GST_MANDATORY    = 40_00_000   # ₹40L — above this, GST is mandatory

    # Search narrations + raw text for GST numbers
    all_text = raw_text + " ".join(
        tx.get("description", "") for tx in transactions
    )
    gst_matches = GST_RE.findall(all_text)
    unique_gstin = set(gst_matches)

    if not unique_gstin:
        # No GSTIN found → check if turnover suggests registration should exist
        credits = [(tx.get("credit") or 0) for tx in transactions if (tx.get("credit") or 0) > 0]
        if not credits:
            return RuleFinding(rule_id="GST_TURNOVER_MISMATCH", fired=False, weight=WEIGHT,
                               detail="No GST number in statement — turnover below mandatory threshold or individual")
        dates = [tx["date"] for tx in transactions if tx.get("date")]
        period_months = max((max(dates) - min(dates)).days / 30.44, 1) if len(dates) >= 2 else 1
        avg_monthly = sum(credits) / period_months
        implied_annual = avg_monthly * 12
        if implied_annual > GST_MANDATORY:
            return RuleFinding(
                rule_id="GST_TURNOVER_MISMATCH", fired=True, weight=WEIGHT,
                detail=f"Implied annual turnover ₹{implied_annual:,.0f} exceeds ₹40L GST threshold "
                       f"but no GSTIN found in statement — business may be informal or suppressing registration",
            )
        return RuleFinding(rule_id="GST_TURNOVER_MISMATCH", fired=False, weight=WEIGHT,
                           detail="No GSTIN found; implied turnover below GST mandatory threshold")

    # GSTIN found — check if turnover is consistent with a registered business
    credits = [(tx.get("credit") or 0) for tx in transactions if (tx.get("credit") or 0) > 0]
    dates   = [tx["date"] for tx in transactions if tx.get("date")]
    if not credits or len(dates) < 2:
        return RuleFinding(rule_id="GST_TURNOVER_MISMATCH", fired=False, weight=WEIGHT,
                           detail=f"GSTIN {list(unique_gstin)[0]} found — insufficient data to verify turnover")

    period_months  = max((max(dates) - min(dates)).days / 30.44, 1)
    avg_monthly    = sum(credits) / period_months
    implied_annual = avg_monthly * 12

    if implied_annual < GST_MIN_TURNOVER:
        return RuleFinding(
            rule_id="GST_TURNOVER_MISMATCH", fired=True, weight=WEIGHT,
            detail=f"GSTIN ({list(unique_gstin)[0]}) present but implied annual turnover only "
                   f"₹{implied_annual:,.0f} — too low for a genuine GST-registered business; "
                   f"may indicate manufactured transactions or dummy GSTIN",
            flagged_transactions=[],
        )

    return RuleFinding(
        rule_id="GST_TURNOVER_MISMATCH", fired=False, weight=WEIGHT,
        detail=f"GSTIN found; implied annual turnover ₹{implied_annual:,.0f} consistent with registration",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 8: SALARY_STRUCTURING (weight 25)
# Multiple credits between ₹1.5L–₹1.99L appearing in different months.
# Classic structuring to stay below ₹2L TDS threshold.
# ─────────────────────────────────────────────────────────────────────────────
def rule_salary_structuring(transactions: list[dict]) -> RuleFinding:
    WEIGHT   = 25
    LOW      = 1_50_000   # ₹1.5L
    HIGH     = 1_99_999   # ₹1.99L
    MIN_OCCURRENCES = 2

    structured = [
        (i, tx)
        for i, tx in enumerate(transactions)
        if LOW <= (tx.get("credit") or 0) <= HIGH
    ]

    if not structured:
        return RuleFinding(rule_id="SALARY_STRUCTURING", fired=False, weight=WEIGHT,
                           detail="No credits in ₹1.5L–₹1.99L TDS-structuring band")

    # Check they appear in multiple distinct months
    months = set()
    for _, tx in structured:
        dt = tx.get("date")
        if dt:
            months.add(dt.strftime("%Y-%m"))

    if len(months) >= MIN_OCCURRENCES:
        amounts = [f"₹{tx.get('credit'):,.0f}" for _, tx in structured[:3]]
        return RuleFinding(
            rule_id="SALARY_STRUCTURING", fired=True, weight=WEIGHT,
            detail=f"{len(structured)} credit(s) structured in ₹1.5L–₹1.99L TDS band "
                   f"across {len(months)} month(s): {', '.join(amounts)} — "
                   f"consistent with splitting income to avoid ₹2L TDS deduction",
            flagged_transactions=[i for i, _ in structured],
        )
    return RuleFinding(
        rule_id="SALARY_STRUCTURING", fired=False, weight=WEIGHT,
        detail=f"{len(structured)} credit(s) in TDS band but only in {len(months)} month(s) — insufficient for pattern",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 9: VENDOR_SELF_TRANSFER (weight 30)
# Credits from narrations containing the same keywords as the account holder
# name or business name visible elsewhere in the statement.
# Indicates money recycled from own accounts or related entities.
# ─────────────────────────────────────────────────────────────────────────────
def rule_vendor_self_transfer(
    transactions: list[dict],
    raw_text: str = "",
) -> RuleFinding:
    WEIGHT = 30

    # Extract account holder / business name from common patterns in raw_text
    name_patterns = [
        re.compile(r"(?:Name|Account Name|A/C Name|Beneficiary)[:\s]+([A-Z][A-Z\s&.]{4,40})", re.IGNORECASE),
        re.compile(r"(?:M/S|M/s|MR|MRS|MS)\.?\s+([A-Z][A-Z\s&.]{4,40})", re.IGNORECASE),
    ]
    account_name = ""
    for pattern in name_patterns:
        m = pattern.search(raw_text)
        if m:
            account_name = m.group(1).strip()
            break

    if not account_name or len(account_name) < 4:
        return RuleFinding(rule_id="VENDOR_SELF_TRANSFER", fired=False, weight=WEIGHT,
                           detail="Account holder name not extractable — self-transfer check skipped")

    # Tokenise name: meaningful words only (skip stop words)
    STOP = {"ltd", "pvt", "llp", "co", "and", "the", "of", "mr", "mrs", "ms", "kumar", "singh"}
    tokens = [
        w.lower() for w in re.split(r"\s+", account_name)
        if len(w) >= 4 and w.lower() not in STOP
    ]

    if not tokens:
        return RuleFinding(rule_id="VENDOR_SELF_TRANSFER", fired=False, weight=WEIGHT,
                           detail="No meaningful name tokens extracted for self-transfer check")

    # Find credit narrations that match any name token
    flagged = []
    for i, tx in enumerate(transactions):
        if not tx.get("credit"):
            continue
        desc = tx.get("description", "").lower()
        if any(tok in desc for tok in tokens):
            flagged.append(i)

    MIN_MATCHES = 2
    if len(flagged) >= MIN_MATCHES:
        total = sum(transactions[i].get("credit", 0) for i in flagged)
        return RuleFinding(
            rule_id="VENDOR_SELF_TRANSFER", fired=True, weight=WEIGHT,
            detail=f"{len(flagged)} credit(s) totalling ₹{total:,.0f} from narrations matching "
                   f"account name tokens '{', '.join(tokens[:2])}' — "
                   f"suggests credits from own or related accounts",
            flagged_transactions=flagged,
        )
    return RuleFinding(
        rule_id="VENDOR_SELF_TRANSFER", fired=False, weight=WEIGHT,
        detail=f"No significant self-transfer pattern (matched {len(flagged)} narration(s), need ≥{MIN_MATCHES})",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 10: EMI_GHOST (weight 25)
# Recurring debit of consistent amount present in months 1-3 but absent in 4-6.
# Borrower may have closed a loan to show reduced debt burden before applying.
# ─────────────────────────────────────────────────────────────────────────────
def rule_emi_ghost(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 25
    TOLERANCE = 0.10   # ±10% for "same amount"
    MIN_MONTHLY = 100  # minimum debit to be considered EMI

    groups = _group_by_month(transactions)
    months = _sorted_months(groups)

    if len(months) < 5:
        return RuleFinding(rule_id="EMI_GHOST", fired=False, weight=WEIGHT,
                           detail="Statement too short to evaluate EMI ghost pattern (<5 months)")

    early_months = months[:3]
    late_months  = months[-3:]

    # Find recurring debit amounts in early period (appear in ≥2 of first 3 months)
    early_debits: dict[int, int] = defaultdict(int)   # bucket → month_count
    for m in early_months:
        seen_buckets = set()
        for tx in groups[m]:
            d = tx.get("debit") or 0
            if d >= MIN_MONTHLY:
                bucket = round(d / (d * TOLERANCE + 1)) * round(d * TOLERANCE + 1)
                bucket = int(round(d / 500) * 500)   # round to nearest ₹500
                seen_buckets.add(bucket)
        for b in seen_buckets:
            early_debits[b] += 1

    # EMI candidates: appear in ≥2 early months
    emi_candidates = {b: cnt for b, cnt in early_debits.items() if cnt >= 2 and b >= MIN_MONTHLY}

    if not emi_candidates:
        return RuleFinding(rule_id="EMI_GHOST", fired=False, weight=WEIGHT,
                           detail="No recurring debit pattern found in early months")

    # Check if any candidate is absent in late months (≤1 occurrence)
    ghost_emis = []
    for emi_amount in emi_candidates:
        late_count = 0
        for m in late_months:
            for tx in groups[m]:
                d = tx.get("debit") or 0
                if d > 0 and abs(round(d / 500) * 500 - emi_amount) / max(emi_amount, 1) <= TOLERANCE:
                    late_count += 1
        if late_count == 0:
            ghost_emis.append(emi_amount)

    if ghost_emis:
        amounts = ", ".join(f"₹{a:,.0f}" for a in ghost_emis[:3])
        return RuleFinding(
            rule_id="EMI_GHOST", fired=True, weight=WEIGHT,
            detail=f"Recurring debit(s) {amounts} present in months 1–3 but absent in months 4–6 — "
                   f"suggests a loan was prepaid to reduce apparent debt burden before this application",
        )
    return RuleFinding(
        rule_id="EMI_GHOST", fired=False, weight=WEIGHT,
        detail="Recurring debits consistent across statement period — no ghost EMI pattern",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 11: ROUND_TRIP  (kept from original)
# Large credit before loan date matched by similar debit within 30 days.
# ─────────────────────────────────────────────────────────────────────────────
def rule_round_trip(
    transactions: list[dict],
    loan_date: Optional[datetime] = None,
) -> RuleFinding:
    WEIGHT = 25
    if not loan_date:
        return RuleFinding(rule_id="ROUND_TRIP", fired=False, weight=WEIGHT,
                           detail="Loan application date not provided — round-trip check skipped")

    THRESHOLD      = 50_000
    PRE_LOAN_DAYS  = 60
    RETURN_DAYS    = 30
    TOLERANCE      = 0.10

    window_start = loan_date - timedelta(days=PRE_LOAN_DAYS)
    suspect = [
        (i, tx["date"], tx["credit"])
        for i, tx in enumerate(transactions)
        if (tx.get("credit") or 0) >= THRESHOLD
        and tx.get("date")
        and window_start <= tx["date"] <= loan_date
    ]

    if not suspect:
        return RuleFinding(rule_id="ROUND_TRIP", fired=False, weight=WEIGHT,
                           detail=f"No large credits (>₹{THRESHOLD:,}) in 60-day pre-loan window")

    flagged, matches = [], []
    for ci, cd, ca in suspect:
        for j, tx in enumerate(transactions):
            dd, da = tx.get("date"), tx.get("debit") or 0
            if dd and cd < dd <= cd + timedelta(days=RETURN_DAYS):
                if abs(da - ca) / ca <= TOLERANCE:
                    flagged.extend([ci, j])
                    matches.append(
                        f"₹{ca:,.0f} credited {cd.strftime('%d %b')}, "
                        f"₹{da:,.0f} debited {dd.strftime('%d %b')}"
                    )

    if matches:
        return RuleFinding(
            rule_id="ROUND_TRIP", fired=True, weight=WEIGHT,
            detail=f"Pre-loan balance inflation: {'; '.join(matches[:2])} — "
                   f"money returned within 30 days of pre-loan deposit",
            flagged_transactions=list(set(flagged)),
        )
    credit_details = [f"₹{c:,.0f} on {d.strftime('%d %b')}" for _, d, c in suspect]
    return RuleFinding(rule_id="ROUND_TRIP", fired=False, weight=WEIGHT,
                       detail=f"Large pre-loan credit(s) ({', '.join(credit_details[:3])}) — no matching return debit")


# ─────────────────────────────────────────────────────────────────────────────
# Rule 12: RAPID_FUND_EXTRACTION (weight 25)
# Large credit (>₹1L) followed by debit of ≥80% within 48 hours — at least twice.
# Different from CASH_CYCLING: not limited to cash narrations.
# Indicates the account is a pass-through, not a working business account.
# ─────────────────────────────────────────────────────────────────────────────
def rule_rapid_fund_extraction(transactions: list[dict]) -> RuleFinding:
    WEIGHT    = 25
    THRESHOLD = 1_00_000   # ₹1L
    RATIO     = 0.80       # debit must be ≥80% of credit
    WINDOW    = timedelta(hours=48)
    MIN_COUNT = 2

    hits, flagged = 0, set()
    for i, tx in enumerate(transactions):
        credit = tx.get("credit") or 0
        cd     = tx.get("date")
        if credit < THRESHOLD or not cd:
            continue
        for j, tx2 in enumerate(transactions):
            if i == j:
                continue
            debit = tx2.get("debit") or 0
            dd    = tx2.get("date")
            if debit == 0 or not dd:
                continue
            if cd <= dd <= cd + WINDOW and debit >= RATIO * credit:
                hits += 1
                flagged.update([i, j])
                break

    if hits >= MIN_COUNT:
        return RuleFinding(
            rule_id="RAPID_FUND_EXTRACTION", fired=True, weight=WEIGHT,
            detail=f"{hits} instance(s) of ≥₹{THRESHOLD:,} credited then ≥80% debited within 48 hours — "
                   f"account functions as a pass-through, not a genuine business account",
            flagged_transactions=list(flagged),
        )
    return RuleFinding(
        rule_id="RAPID_FUND_EXTRACTION", fired=False, weight=WEIGHT,
        detail=f"No rapid fund extraction pattern (found {hits} instance, need ≥{MIN_COUNT})",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule 13: NEGATIVE_BALANCE (weight 20)
# Any transaction shows a negative closing balance.
# Genuine fabricated statements often miss overdraft reality;
# or if present, it signals hidden liabilities not declared.
# ─────────────────────────────────────────────────────────────────────────────
def rule_negative_balance(transactions: list[dict]) -> RuleFinding:
    WEIGHT = 20
    flagged = [
        i for i, tx in enumerate(transactions)
        if tx.get("balance") is not None and tx["balance"] < 0
    ]
    if flagged:
        worst = min(transactions[i]["balance"] for i in flagged)
        return RuleFinding(
            rule_id="NEGATIVE_BALANCE", fired=True, weight=WEIGHT,
            detail=f"{len(flagged)} transaction(s) show negative balance (worst: ₹{worst:,.0f}) — "
                   f"indicates overdraft usage or undisclosed liabilities",
            flagged_transactions=flagged,
        )
    return RuleFinding(rule_id="NEGATIVE_BALANCE", fired=False, weight=WEIGHT,
                       detail="No negative balances — account stays positive throughout")


# ─────────────────────────────────────────────────────────────────────────────
# Orchestrator
# ─────────────────────────────────────────────────────────────────────────────
def run_all_rules(
    transactions: list[dict],
    fonts: list[str],          # kept for API compatibility, no longer used
    metadata: dict,            # kept for API compatibility, no longer used
    loan_date: Optional[datetime] = None,
    raw_text: str = "",
) -> tuple[int, str, list[RuleFinding]]:
    """
    Run all 13 rules and return (score, verdict, findings).

    Verdict thresholds:
      > 70  → REJECT  (auto, no Claude)
      25–70 → REVIEW  (Claude narrative + benchmark)
      < 25  → PASS    (auto, no Claude)
    """
    findings = [
        rule_balance_math(transactions),
        rule_future_date(transactions),
        rule_duplicate_txn(transactions),
        rule_sudden_activation(transactions),
        rule_closing_balance_inflation(transactions),
        rule_cash_cycling(transactions),
        rule_gst_turnover_mismatch(transactions, raw_text),
        rule_salary_structuring(transactions),
        rule_vendor_self_transfer(transactions, raw_text),
        rule_emi_ghost(transactions),
        rule_round_trip(transactions, loan_date),
        rule_rapid_fund_extraction(transactions),
        rule_negative_balance(transactions),
    ]

    score = min(100, sum(f.weight for f in findings if f.fired))

    if score > 70:
        verdict = "REJECT"
    elif score >= 25:
        verdict = "REVIEW"
    else:
        verdict = "PASS"

    return score, verdict, findings

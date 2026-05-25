"""
claude_analyzer.py — Claude explanation generator + financial health utilities.

Models:
  claude-sonnet-4-20250514   — main 3-sentence narrative (high stakes, senior analyst)
  claude-3-5-haiku-20241022  — benchmark generation + health score explanation (utility calls)
"""

import json
import anthropic
from typing import Optional


SONNET_MODEL = "claude-sonnet-4-6"
HAIKU_MODEL  = "claude-3-5-haiku-20241022"
MAX_TOKENS   = 300


# ── Health Score ──────────────────────────────────────────────────────────────

def compute_health_score(metrics: dict) -> int:
    """
    Formula-based financial health score (0–100) derived from metrics.

    Components:
      Surplus   (40 pts) — what % of income is left after spending
      Stability (30 pts) — how consistent monthly income is
      Balance   (30 pts) — closing balance as a cushion vs avg monthly income

    Returns int in [0, 100].
    """
    avg_credit = metrics.get("avg_monthly_credit", 0) or 0
    avg_debit  = metrics.get("avg_monthly_debit",  0) or 0
    closing    = metrics.get("closing_balance",     0) or 0
    inc_mean   = metrics.get("monthly_income_mean", 0) or 0
    inc_std    = metrics.get("monthly_income_std",  0) or 0

    # Surplus component: fraction of income retained
    if avg_credit > 0:
        surplus_ratio = max(0.0, (avg_credit - avg_debit) / avg_credit)
    else:
        surplus_ratio = 0.0
    surplus_pts = surplus_ratio * 40

    # Stability component: 1 − coefficient of variation (lower CV → more stable)
    if inc_mean > 0:
        cv = min(1.0, inc_std / inc_mean)
        stability_pts = (1 - cv) * 30
    else:
        stability_pts = 0.0

    # Balance cushion: months of income held as closing balance (capped at 1)
    if avg_credit > 0:
        cushion = min(1.0, closing / avg_credit)
        balance_pts = cushion * 30
    else:
        balance_pts = 0.0

    return max(0, min(100, int(surplus_pts + stability_pts + balance_pts)))


# ── Dynamic Benchmark ─────────────────────────────────────────────────────────

def generate_benchmark(
    bank_name: Optional[str],
    avg_monthly_credit: float,
    months_covered: float,
    api_key: str,
) -> dict:
    """
    Call Claude Haiku to generate a benchmark borrower profile calibrated to
    the applicant's income band.

    Returns a dict with keys:
      avg_monthly_credit, debit_credit_ratio, cash_withdrawal_pct,
      emi_burden_pct, surplus_ratio, health_score, benchmark_label

    On failure returns an empty dict.
    """
    client = anthropic.Anthropic(api_key=api_key)

    prompt = f"""You are a credit data analyst at FlexiLoans, an Indian NBFC that lends to MSMEs \
with an average ticket size of ₹6 lakh across Tier 2 and Tier 3 cities in India. \
Their typical approved borrower is a small trader or manufacturer with 2-5 years in business.

Based on this borrower profile:
- Bank: {bank_name or "Unknown"}
- Average monthly credit: ₹{avg_monthly_credit:,.0f}
- Statement period: {months_covered:.1f} months
- Loan amount likely being applied for: estimated from income

Generate a realistic benchmark profile for a typical approved FlexiLoans borrower \
at a similar income level. Return ONLY a JSON object with exactly these keys:

{{
  "avg_monthly_credit": float,
  "debit_credit_ratio": float,
  "cash_withdrawal_pct": float,
  "emi_burden_pct": float,
  "surplus_ratio": float,
  "health_score": int,
  "benchmark_label": "one sentence describing this typical borrower profile"
}}

No explanation. No markdown. Raw JSON only."""

    try:
        message = client.messages.create(
            model=HAIKU_MODEL,
            max_tokens=256,
            messages=[{"role": "user", "content": prompt}],
        )
        raw = message.content[0].text.strip()
        # Strip any accidental markdown fences
        if raw.startswith("```"):
            raw = raw.split("```")[1]
            if raw.startswith("json"):
                raw = raw[4:]
        return json.loads(raw)
    except (anthropic.APIError, json.JSONDecodeError, Exception):
        return {}


# ── Health Score Explanation ──────────────────────────────────────────────────

def generate_health_score_explanation(
    health_score: int,
    metrics: dict,
    api_key: str,
) -> str:
    """
    Call Claude Haiku for a single sentence explaining why this borrower
    received their health score, referencing specific numbers from metrics.

    Returns a plain string. Falls back to empty string on error.
    """
    client = anthropic.Anthropic(api_key=api_key)

    avg_credit = metrics.get("avg_monthly_credit", 0)
    avg_debit  = metrics.get("avg_monthly_debit",  0)
    closing    = metrics.get("closing_balance",     0)
    inc_std    = metrics.get("monthly_income_std",  0)
    inc_mean   = metrics.get("monthly_income_mean", 0)

    surplus_pct = (
        round(((avg_credit - avg_debit) / avg_credit) * 100, 1)
        if avg_credit > 0 else 0
    )
    cv_pct = round((inc_std / inc_mean) * 100, 1) if inc_mean > 0 else 0

    prompt = f"""A FlexiLoans MSME loan applicant received a financial health score of {health_score}/100.

Key metrics:
- Avg monthly income: ₹{avg_credit:,.0f}
- Avg monthly spend: ₹{avg_debit:,.0f}
- Surplus retained: {surplus_pct}% of income
- Income variability (CV): {cv_pct}%
- Closing balance: ₹{closing:,.0f}

Write exactly ONE sentence (max 25 words) explaining why this borrower scored {health_score}/100 on \
financial health. Reference at least one specific number. No preamble. Output the sentence only."""

    try:
        message = client.messages.create(
            model=HAIKU_MODEL,
            max_tokens=80,
            messages=[{"role": "user", "content": prompt}],
        )
        return message.content[0].text.strip()
    except (anthropic.APIError, Exception):
        return ""


# ── Prompt helpers ────────────────────────────────────────────────────────────

def _format_all_fired_rules(findings: list) -> str:
    """
    Format ALL fired rules (not just top 3) sorted by weight DESC.
    Each line: "- RULE_ID (weight W): {detail[:180]}"
    Falls back to top-3 for small/no-cluster paths (same budget).
    """
    fired = sorted([f for f in findings if f.fired], key=lambda x: x.weight, reverse=True)
    if not fired:
        return "None — no fraud signals detected"
    return "\n".join(
        f"- {f.rule_id} (weight {f.weight}): {f.detail[:180]}"
        for f in fired
    )


def _format_cluster_section(cluster_summaries: list, top_n: int = 2) -> str:
    """
    Render top_n most anomalous cluster summaries into a prompt section string.
    Returns "" if cluster_summaries is None or empty (fallback → no cluster section).
    """
    if not cluster_summaries:
        return ""

    top = sorted(cluster_summaries, key=lambda s: s.anomaly_score, reverse=True)[:top_n]
    labels = ["A", "B", "C", "D"]
    lines = ["\n── ANOMALOUS TRANSACTION CLUSTERS ────────────────────────────────"]

    for letter, cluster in zip(labels, top):
        pct_credit = int(cluster.centroid_is_credit * 100)
        lines.append(
            f'\nCluster {letter} — "{cluster.label}" '
            f'(anomaly {cluster.anomaly_score:.2f}, {cluster.size} txns, '
            f'{cluster.rule_overlap_count} rule-flagged)'
        )
        lines.append(
            f'  Centroid: avg ₹{cluster.centroid_amount:,.0f}, {pct_credit}% credits'
        )
        lines.append("  Examples:")
        for rep in cluster.representative_txns:
            dr = rep.get("debit")
            cr = rep.get("credit")
            if cr:
                amount_str = f"CR ₹{cr:,.0f}"
            elif dr:
                amount_str = f"DR ₹{dr:,.0f}"
            else:
                amount_str = "—"
            flag_marker = "  [FLAGGED]" if rep.get("is_flagged") else ""
            desc = rep.get("description", "")[:55]
            lines.append(f'    • {rep.get("date_str", "")} | {desc} | {amount_str}{flag_marker}')

    return "\n".join(lines)


# ── Main Narrative (Sonnet) ───────────────────────────────────────────────────

def generate_explanation(
    score: int,
    verdict: str,
    findings: list,               # list of RuleFinding objects
    metrics: dict,
    account_tags: list,
    bank_name: Optional[str],
    period: Optional[str],
    loan_date: Optional[str],
    api_key: str,
    cluster_summaries: list = None,   # NEW: list[ClusterSummary] | None
) -> str:
    """
    Call Claude Sonnet and return a plain-English 3-sentence explanation
    for the credit officer.

    When cluster_summaries is provided (large statements), the prompt includes
    KMeans-derived anomaly cluster samples — keeping token cost bounded (~1000 tokens)
    regardless of statement size (50 or 5000 transactions).

    When cluster_summaries is None or [] (small statements <10 txns), falls back
    to the top-3 rules approach (~400 tokens) — identical to the original behaviour.

    Returns an error string if the API call fails.
    """
    client = anthropic.Anthropic(api_key=api_key)

    def inr(v: float) -> str:
        return f"₹{v:,.0f}"

    total_credits      = inr(metrics.get("total_credits", 0))
    total_debits       = inr(metrics.get("total_debits", 0))
    avg_monthly_credit = inr(metrics.get("avg_monthly_credit", 0))
    avg_monthly_debit  = inr(metrics.get("avg_monthly_debit", 0))
    largest_credit     = inr(metrics.get("largest_single_credit", 0))
    opening_bal        = inr(metrics.get("opening_balance", 0))
    closing_bal        = inr(metrics.get("closing_balance", 0))
    period_months      = metrics.get("period_months", 1)
    tx_count           = metrics.get("credit_count", 0) + metrics.get("debit_count", 0)

    # ── Fired rules section ───────────────────────────────────────────────────
    if cluster_summaries:
        # Large statement path: ALL fired rules (bounded by total rule count = 13)
        findings_text = _format_all_fired_rules(findings)
    else:
        # Small statement path: top-3 only (original behaviour)
        fired = sorted([f for f in findings if f.fired], key=lambda x: x.weight, reverse=True)
        TOP_N = 3
        if fired:
            findings_text = "\n".join(
                f"- {f.rule_id} (weight {f.weight}): {f.detail[:200]}"
                for f in fired[:TOP_N]
            )
            if len(fired) > TOP_N:
                findings_text += f"\n- ...and {len(fired) - TOP_N} more rule(s) also fired"
        else:
            findings_text = "None — no fraud signals detected"

    fired_count = sum(1 for f in findings if f.fired)

    # ── Cluster section (empty string if no clusters) ─────────────────────────
    cluster_section = _format_cluster_section(cluster_summaries or [])

    prompt = f"""You are a senior credit risk analyst at an Indian NBFC reviewing a bank statement for fraud.

Bank: {bank_name or 'Unknown'}
Statement Period: {period or 'Unknown'} ({period_months:.1f} months)
Loan Application Date: {loan_date or 'Not provided'}
Total Transactions Analysed: {tx_count}

── FINANCIAL SUMMARY ──────────────────────────────────────────────────────────
Total Credits: {total_credits} | Total Debits: {total_debits}
Avg Monthly Credit: {avg_monthly_credit} | Avg Monthly Debit: {avg_monthly_debit}
Largest Single Credit: {largest_credit}
Opening Balance: {opening_bal} | Closing Balance: {closing_bal}

── FRAUD SCORE ────────────────────────────────────────────────────────────────
Score: {score}/100   Verdict: {verdict}
Account Tags: {', '.join(account_tags) if account_tags else 'none'}{cluster_section}

── ALL FIRED RULES ({fired_count} of 13) ──────────────────────────────────────
{findings_text}

── INSTRUCTION ────────────────────────────────────────────────────────────────
Write exactly 3 sentences for a credit officer making a loan decision now:
1. Overall risk level and why — cite the score and the single most damning rule.
2. Most concerning finding in plain terms — use specific ₹ amounts wherever available.
3. Recommended action: approve / escalate to senior analyst / reject — be direct.

Be specific. Use ₹ amounts. No jargon. No bullet points. Just 3 sentences."""

    try:
        message = client.messages.create(
            model=SONNET_MODEL,
            max_tokens=MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
        )
        return message.content[0].text.strip()
    except anthropic.APIError as e:
        return f"AI explanation unavailable: {str(e)}"
    except Exception as e:
        return f"AI explanation unavailable: {str(e)}"

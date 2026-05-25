"""
near_analyzer.py — Explanation generation via NEAR AI Cloud (TEE).
Uses NEAR AI's OpenAI-compatible inference API backed by Intel TDX attestation.
Model runs inside a Trusted Execution Environment — raw financial data never
readable by anyone outside the enclave, not even NEAR AI's own servers.

API docs: https://docs.near.ai/inference
Base URL:  https://inference.api.near.ai/v1
Auth:      Authorization: Bearer <NEAR_AI_API_KEY>
"""

import json
import requests
from typing import Optional

NEAR_AI_BASE_URL = "https://inference.api.near.ai/v1"

# Best available TEE-hosted model on NEAR AI Cloud
# Qwen3-30B is the flagship; fall back to smaller if quota exceeded
PREFERRED_MODEL = "qwen/qwen3-30b-a3b"
FALLBACK_MODEL = "qwen/qwen2.5-72b-instruct"


def generate_explanation_tee(
    score: int,
    verdict: str,
    findings: list,
    metrics: dict,
    account_tags: list[str],
    bank_name: Optional[str],
    period: Optional[str],
    loan_date: Optional[str],
    api_key: str,
) -> tuple[str, Optional[str]]:
    """
    Call NEAR AI inference API (TEE) and return (explanation, model_used).
    Returns (error_string, None) on failure.

    The model runs inside an Intel TDX enclave — attestation is fetched
    separately via near_attestation.py.
    """
    if not api_key:
        return "NEAR AI API key not configured.", None

    fired = [f for f in findings if f.fired]
    findings_text = (
        "\n".join(f"- {f.rule_id} (weight {f.weight}): {f.detail}" for f in fired)
        if fired else "None — no fraud signals detected"
    )

    def inr(v: float) -> str:
        return f"₹{v:,.0f}"

    prompt = f"""You are a senior credit risk analyst at an Indian NBFC reviewing a bank statement for fraud.

Bank: {bank_name or 'Unknown'}
Statement Period: {period or 'Unknown'} ({metrics.get('period_months', 1):.1f} months)
Loan Application Date: {loan_date or 'Not provided'}

Financial Summary:
- Total Credits: {inr(metrics.get('total_credits', 0))} | Total Debits: {inr(metrics.get('total_debits', 0))}
- Avg Monthly Credit: {inr(metrics.get('avg_monthly_credit', 0))} | Avg Monthly Debit: {inr(metrics.get('avg_monthly_debit', 0))}
- Largest Single Credit: {inr(metrics.get('largest_single_credit', 0))}
- Opening Balance: {inr(metrics.get('opening_balance', 0))} | Closing Balance: {inr(metrics.get('closing_balance', 0))}

Fraud Score: {score}/100
Verdict: {verdict}
Account Tags: {', '.join(account_tags) if account_tags else 'none'}

Rules that fired:
{findings_text}

Write exactly 3 sentences for a credit officer who has to make a loan decision now:
1. What the overall risk level is and why — cite the score and the single most damning rule.
2. The most concerning finding explained in plain terms — use specific rupee amounts wherever available.
3. What the credit officer should do next: approve, escalate to senior analyst, or reject — be direct.

Rules: Be specific. Use ₹ amounts. No jargon. No bullet points. Just 3 sentences."""

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    payload = {
        "model": PREFERRED_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 300,
        "temperature": 0.3,
    }

    for model in [PREFERRED_MODEL, FALLBACK_MODEL]:
        payload["model"] = model
        try:
            resp = requests.post(
                f"{NEAR_AI_BASE_URL}/chat/completions",
                headers=headers,
                json=payload,
                timeout=30,
            )
            if resp.status_code == 200:
                data = resp.json()
                text = data["choices"][0]["message"]["content"].strip()
                return text, model
            elif resp.status_code in (429, 503):
                # Rate limited or quota — try fallback model
                continue
            else:
                return f"NEAR AI error {resp.status_code}: {resp.text[:200]}", None
        except requests.Timeout:
            return "NEAR AI inference timed out (>30s).", None
        except Exception as e:
            return f"NEAR AI request failed: {str(e)}", None

    return "NEAR AI: all models unavailable.", None

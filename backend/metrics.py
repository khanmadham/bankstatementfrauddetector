"""
metrics.py — Financial metrics calculator for bank statement transactions.
Computes totals, averages, period length, and balance statistics.
"""

import statistics
from datetime import datetime
from typing import Optional


def compute_metrics(transactions: list[dict]) -> dict:
    """
    Compute financial metrics from the parsed transaction list.

    Args:
        transactions: list of transaction dicts from parser.py
                      each has: date, debit, credit, balance

    Returns:
        dict with all financial metrics (values are float or int, never None)
    """
    if not transactions:
        return _empty_metrics()

    credits = [tx["credit"] for tx in transactions if tx.get("credit") and tx["credit"] > 0]
    debits = [tx["debit"] for tx in transactions if tx.get("debit") and tx["debit"] > 0]
    balances = [tx["balance"] for tx in transactions if tx.get("balance") is not None]
    dates = [tx["date"] for tx in transactions if tx.get("date") is not None]

    total_credits = sum(credits)
    total_debits = sum(debits)
    net_change = total_credits - total_debits

    # Period length in months
    if len(dates) >= 2:
        period_days = (max(dates) - min(dates)).days
        period_months = max(period_days / 30.44, 1.0)  # at least 1 month to avoid div/0
    elif len(dates) == 1:
        period_months = 1.0
    else:
        period_months = 1.0

    avg_monthly_credit = total_credits / period_months
    avg_monthly_debit = total_debits / period_months

    largest_single_credit = max(credits) if credits else 0.0
    largest_single_debit = max(debits) if debits else 0.0

    # Balance stats
    opening_balance = balances[0] if balances else 0.0
    closing_balance = balances[-1] if balances else 0.0
    avg_monthly_balance = statistics.mean(balances) if balances else 0.0
    balance_volatility = statistics.stdev(balances) if len(balances) >= 2 else 0.0

    # Monthly breakdown for income consistency
    monthly_credits = _group_by_month(
        [(tx["date"], tx["credit"]) for tx in transactions
         if tx.get("date") and tx.get("credit") and tx["credit"] > 0]
    )
    monthly_income_std = 0.0
    monthly_income_mean = 0.0
    if len(monthly_credits) >= 2:
        monthly_totals = list(monthly_credits.values())
        monthly_income_mean = statistics.mean(monthly_totals)
        monthly_income_std = statistics.stdev(monthly_totals)

    return {
        "total_credits": round(total_credits, 2),
        "total_debits": round(total_debits, 2),
        "net_change": round(net_change, 2),
        "opening_balance": round(opening_balance, 2),
        "closing_balance": round(closing_balance, 2),
        "avg_monthly_credit": round(avg_monthly_credit, 2),
        "avg_monthly_debit": round(avg_monthly_debit, 2),
        "largest_single_credit": round(largest_single_credit, 2),
        "largest_single_debit": round(largest_single_debit, 2),
        "credit_count": len(credits),
        "debit_count": len(debits),
        "period_months": round(period_months, 2),
        "avg_monthly_balance": round(avg_monthly_balance, 2),
        "balance_volatility": round(balance_volatility, 2),
        "monthly_income_mean": round(monthly_income_mean, 2),
        "monthly_income_std": round(monthly_income_std, 2),
    }


def _group_by_month(date_amount_pairs: list[tuple]) -> dict[str, float]:
    """Group amounts by YYYY-MM and sum them."""
    monthly: dict[str, float] = {}
    for dt, amount in date_amount_pairs:
        key = dt.strftime("%Y-%m")
        monthly[key] = monthly.get(key, 0.0) + amount
    return monthly


def _empty_metrics() -> dict:
    """Return zeroed metrics when no transactions are available."""
    return {
        "total_credits": 0.0,
        "total_debits": 0.0,
        "net_change": 0.0,
        "opening_balance": 0.0,
        "closing_balance": 0.0,
        "avg_monthly_credit": 0.0,
        "avg_monthly_debit": 0.0,
        "largest_single_credit": 0.0,
        "largest_single_debit": 0.0,
        "credit_count": 0,
        "debit_count": 0,
        "period_months": 0.0,
        "avg_monthly_balance": 0.0,
        "balance_volatility": 0.0,
        "monthly_income_mean": 0.0,
        "monthly_income_std": 0.0,
    }

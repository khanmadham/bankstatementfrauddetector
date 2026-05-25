"""
chunker.py — KMeans-based transaction compression for large MSME bank statements.

Problem: MSME statements can have 1000s–3000s transactions. Sending raw transactions
to Claude is cost-prohibitive and hits context limits. This module:
  1. Extracts a 7-feature vector per transaction (amount, type, timing, cash, etc.)
  2. Runs KMeans (k=6) to cluster similar transactions
  3. Scores each cluster by anomaly level (variance + centroid unusualness + rule overlap)
  4. Returns the top-k cluster summaries with representative examples

The calling code (main.py) only passes two cluster summaries to Claude — regardless of
whether the statement has 50 or 5000 transactions. Token cost stays bounded.
"""

import re
import math
from dataclasses import dataclass, field
from typing import Optional

import numpy as np
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

# ── Regex constants (same as rules.py — kept local to avoid circular imports) ──
CASH_DEP_RE = re.compile(
    r"\b(cash\s*dep|cdp|cash\s*deposit|cash\s*cr)\b", re.IGNORECASE
)
CASH_WDL_RE = re.compile(
    r"\b(atm|cash\s*wdl|cash\s*withdrawal|cdm|atw|withdraw|cash\s*dr)\b", re.IGNORECASE
)

KMEANS_MIN_TRANSACTIONS = 10   # below this, skip clustering entirely


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass
class TransactionFeatures:
    """7-feature vector for one transaction, plus its original index."""
    idx: int                  # index in the original transactions list
    amount: float             # max(credit, debit) — raw before scaling
    is_credit: float          # 1.0 = credit, 0.0 = debit
    day_of_week: float        # 0.0 (Mon) – 1.0 (Sun), 0.5 if date missing
    is_cash: float            # 1.0 if narration matches cash deposit/withdrawal regex
    is_round_number: float    # 1.0 if amount > 0 and amount % 1000 == 0
    balance_delta: float      # balance[i] – balance[i-1]; 0.0 if unavailable
    relative_amount: float    # amount / avg_monthly_credit, clipped [0, 10]


@dataclass
class ClusterSummary:
    """Compressed representation of one KMeans cluster for the Claude prompt."""
    cluster_id: int
    size: int                              # number of transactions in cluster
    centroid_amount: float                 # mean raw amount in cluster
    centroid_is_credit: float              # fraction of credits in cluster (0.0–1.0)
    variance_score: float                  # normalised intra-cluster amount variance
    anomaly_score: float                   # composite score 0.0–1.0 (higher = more anomalous)
    rule_overlap_count: int                # how many cluster members are in flagged_indices
    representative_txns: list             # list of dicts: {date_str, description, debit, credit, balance, is_flagged}
    label: str                             # human label e.g. "Large credits"


# ── Public entry point ────────────────────────────────────────────────────────

def chunk_transactions(
    transactions: list,
    flagged_indices: set,
    metrics: dict,
    k: int = 6,
    n_representatives: int = 4,
) -> list:
    """
    Compress N transactions into k ClusterSummary objects sorted by anomaly_score DESC.

    Returns [] when:
      - transactions is empty
      - len(transactions) < KMEANS_MIN_TRANSACTIONS (too few to cluster meaningfully)

    Args:
        transactions:      list[dict] from parser.py (unchanged schema)
        flagged_indices:   set[int] — union of all flagged_transactions from fired RuleFindings
        metrics:           dict from compute_metrics() — used for relative_amount feature
        k:                 number of KMeans clusters (default 6)
        n_representatives: example transactions per cluster in output (default 4)
    """
    n = len(transactions)
    if n < KMEANS_MIN_TRANSACTIONS:
        return []

    # Cap k to number of transactions
    k = min(k, n)

    # ── 1. Feature extraction ─────────────────────────────────────────────────
    features, X = _extract_features(transactions, metrics)

    # ── 2. KMeans ────────────────────────────────────────────────────────────
    labels, centroids = _run_kmeans(X, k)

    # ── 3. Build ClusterSummary for each cluster ──────────────────────────────
    avg_monthly = metrics.get("avg_monthly_credit", 0) or 1.0
    summaries = []

    for cid in range(k):
        mask = labels == cid
        if not mask.any():
            continue

        cluster_feats = [f for f, m in zip(features, mask) if m]
        cluster_idxs  = {f.idx for f in cluster_feats}
        cluster_txns   = [transactions[f.idx] for f in cluster_feats]
        X_cluster      = X[mask]

        # Raw amounts for statistics
        raw_amounts = [f.amount for f in cluster_feats]
        centroid_amount    = float(np.mean(raw_amounts)) if raw_amounts else 0.0
        centroid_is_credit = float(np.mean([f.is_credit for f in cluster_feats]))

        # Intra-cluster variance (normalised by global amount std)
        global_std = float(np.std([f.amount for f in features])) or 1.0
        cluster_std = float(np.std(raw_amounts)) if len(raw_amounts) > 1 else 0.0
        variance_score = min(1.0, cluster_std / global_std)

        # Rule overlap
        overlap = cluster_idxs & flagged_indices
        rule_overlap_count = len(overlap)

        # Anomaly score
        anomaly_score = _compute_anomaly_score(
            cid, mask, features, centroids[cid], centroids,
            flagged_indices, X
        )

        # Label
        label = _label_cluster(
            centroid_amount, centroid_is_credit,
            variance_score, rule_overlap_count, len(cluster_feats)
        )

        # Representative examples
        reps = _select_representatives(
            cluster_txns, cluster_feats,
            centroids[cid], X_cluster,
            flagged_indices, n_representatives
        )

        summaries.append(ClusterSummary(
            cluster_id=cid,
            size=len(cluster_feats),
            centroid_amount=centroid_amount,
            centroid_is_credit=centroid_is_credit,
            variance_score=variance_score,
            anomaly_score=anomaly_score,
            rule_overlap_count=rule_overlap_count,
            representative_txns=reps,
            label=label,
        ))

    # Sort by anomaly_score DESC, break ties by rule_overlap_count DESC
    summaries.sort(key=lambda s: (s.anomaly_score, s.rule_overlap_count), reverse=True)
    return summaries


# ── Private: feature extraction ───────────────────────────────────────────────

def _extract_features(
    transactions: list,
    metrics: dict,
) -> tuple:
    """
    Build a 7-feature matrix (N × 7) and return (feature_objects, scaled_X).
    StandardScaler is fitted here and not reused externally.
    """
    avg_monthly = metrics.get("avg_monthly_credit", 0) or 1.0

    # Running balance for delta calculation
    prev_balance: Optional[float] = None
    feature_list = []

    for i, tx in enumerate(transactions):
        credit  = tx.get("credit") or 0.0
        debit   = tx.get("debit")  or 0.0
        amount  = max(credit, debit)

        is_credit       = 1.0 if credit > 0 else 0.0
        is_cash         = 1.0 if (
            CASH_DEP_RE.search(tx.get("description", "")) or
            CASH_WDL_RE.search(tx.get("description", ""))
        ) else 0.0
        is_round_number = 1.0 if (amount > 0 and amount % 1000 == 0) else 0.0

        # Day of week: Mon=0, Sun=6 → normalise to [0, 1]
        dt = tx.get("date")
        day_of_week = dt.weekday() / 6.0 if dt else 0.5

        # Balance delta
        balance = tx.get("balance")
        if balance is not None and prev_balance is not None:
            balance_delta = balance - prev_balance
        else:
            balance_delta = 0.0
        if balance is not None:
            prev_balance = balance

        relative_amount = min(10.0, amount / avg_monthly) if avg_monthly > 0 else 0.0

        feature_list.append(TransactionFeatures(
            idx=i,
            amount=amount,
            is_credit=is_credit,
            day_of_week=day_of_week,
            is_cash=is_cash,
            is_round_number=is_round_number,
            balance_delta=balance_delta,
            relative_amount=relative_amount,
        ))

    # Build raw matrix
    X_raw = np.array([
        [
            math.log1p(f.amount),   # log-transform amount to reduce scale dominance
            f.is_credit,
            f.day_of_week,
            f.is_cash,
            f.is_round_number,
            f.balance_delta,        # will be scaled by StandardScaler
            f.relative_amount,
        ]
        for f in feature_list
    ], dtype=np.float32)

    # Scale
    scaler = StandardScaler()
    X_scaled = scaler.fit_transform(X_raw)

    return feature_list, X_scaled


# ── Private: KMeans ───────────────────────────────────────────────────────────

def _run_kmeans(
    X: np.ndarray,
    k: int,
    random_state: int = 42,
) -> tuple:
    """
    Fit KMeans and return (labels, centroids).
    Uses k-means++ init for stable convergence.
    """
    km = KMeans(n_clusters=k, init="k-means++", n_init=10, random_state=random_state)
    labels    = km.fit_predict(X)
    centroids = km.cluster_centers_
    return labels, centroids


# ── Private: anomaly scoring ──────────────────────────────────────────────────

def _compute_anomaly_score(
    cluster_idx: int,
    mask: np.ndarray,
    features: list,
    centroid: np.ndarray,
    all_centroids: np.ndarray,
    flagged_indices: set,
    X: np.ndarray,
) -> float:
    """
    Composite anomaly score for a cluster: (variance + centroid_unusualness + rule_overlap) / 3.
    All components are normalised 0–1. Higher = more anomalous.
    """
    cluster_feats = [f for f, m in zip(features, mask) if m]
    cluster_idxs  = {f.idx for f in cluster_feats}

    # ── Component 1: intra-cluster amount variance ────────────────────────────
    all_amounts = [f.amount for f in features]
    global_std  = float(np.std(all_amounts)) or 1.0
    cluster_amounts = [f.amount for f in cluster_feats]
    cluster_std = float(np.std(cluster_amounts)) if len(cluster_amounts) > 1 else 0.0
    variance_component = min(1.0, cluster_std / global_std)

    # ── Component 2: centroid unusualness ─────────────────────────────────────
    global_mean_centroid = all_centroids.mean(axis=0)
    dist_to_mean = float(np.linalg.norm(centroid - global_mean_centroid))

    # Max inter-centroid distance for normalisation
    max_dist = 0.0
    for i in range(len(all_centroids)):
        for j in range(i + 1, len(all_centroids)):
            d = float(np.linalg.norm(all_centroids[i] - all_centroids[j]))
            if d > max_dist:
                max_dist = d

    centroid_unusualness = dist_to_mean / max_dist if max_dist > 0 else 0.0
    centroid_unusualness = min(1.0, centroid_unusualness)

    # ── Component 3: rule overlap ratio ──────────────────────────────────────
    overlap = cluster_idxs & flagged_indices
    rule_overlap_ratio = len(overlap) / max(len(cluster_idxs), 1)

    score = (variance_component + centroid_unusualness + rule_overlap_ratio) / 3.0
    return round(min(1.0, score), 4)


# ── Private: representative selection ────────────────────────────────────────

def _select_representatives(
    cluster_transactions: list,
    cluster_feature_objs: list,
    centroid: np.ndarray,
    X_cluster: np.ndarray,
    flagged_indices: set,
    n: int,
) -> list:
    """
    Select n representative transactions per cluster.

    Priority:
      1. ceil(n/2) flagged transactions (overlap with rule findings) — highest signal
      2. Remaining slots filled by transactions farthest from cluster centroid (anomalous edge)

    Each entry:
      {date_str, description (≤60 chars), debit, credit, balance, is_flagged}
    """
    n_flagged_slots = math.ceil(n / 2)

    flagged_items   = [(f, tx, x) for f, tx, x in zip(cluster_feature_objs, cluster_transactions, X_cluster)
                       if f.idx in flagged_indices]
    unflagged_items = [(f, tx, x) for f, tx, x in zip(cluster_feature_objs, cluster_transactions, X_cluster)
                       if f.idx not in flagged_indices]

    selected = []

    # Take up to n_flagged_slots from flagged
    for f, tx, _ in flagged_items[:n_flagged_slots]:
        selected.append(_format_rep(tx, is_flagged=True))

    # Fill remaining with farthest-from-centroid unflagged
    remaining_slots = n - len(selected)
    if remaining_slots > 0 and unflagged_items:
        # Compute distances from centroid for unflagged items
        distances = [
            (float(np.linalg.norm(x - centroid)), tx)
            for _, tx, x in unflagged_items
        ]
        distances.sort(key=lambda d: d[0], reverse=True)  # farthest first
        for _, tx in distances[:remaining_slots]:
            selected.append(_format_rep(tx, is_flagged=False))

    return selected


def _format_rep(tx: dict, is_flagged: bool) -> dict:
    """Format a single transaction as a compact representative dict."""
    return {
        "date_str":    tx.get("date_str", ""),
        "description": tx.get("description", "")[:60],
        "debit":       tx.get("debit"),
        "credit":      tx.get("credit"),
        "balance":     tx.get("balance"),
        "is_flagged":  is_flagged,
    }


# ── Private: cluster labelling ───────────────────────────────────────────────

def _label_cluster(
    centroid_amount: float,
    centroid_is_credit: float,
    variance_score: float,
    rule_overlap_count: int,
    cluster_size: int,
) -> str:
    """
    Deterministic label for a cluster — used in the Claude prompt section header.
    Priority order: rule overlap → amount/direction → variance → default.
    """
    overlap_ratio = rule_overlap_count / max(cluster_size, 1)

    if overlap_ratio > 0.5:
        return "Rule-flagged transactions"
    if centroid_is_credit > 0.7 and centroid_amount > 50_000:
        return "Large credits"
    if centroid_is_credit < 0.3 and centroid_amount > 50_000:
        return "Large debits / cash withdrawals"
    if variance_score > 0.7:
        return "High-variance mixed transactions"
    if centroid_is_credit > 0.7 and centroid_amount <= 50_000:
        return "Small frequent credits"
    if centroid_is_credit < 0.3 and centroid_amount <= 50_000:
        return "Small frequent debits"
    return "Routine transactions"

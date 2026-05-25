"""
main.py — FastAPI application.
Single POST /analyze endpoint:
  - Accepts multipart/form-data: PDF file + optional loan_date
  - Runs parser → rules → metrics → tagger → NEAR AI TEE (explanation + attestation)
  - Falls back to Claude if NEAR AI unavailable
  - Returns structured JSON with score, verdict, findings, metrics, autotags, tee
  - Deletes temp file immediately after analysis (try/finally)

Explanation priority:
  1. NEAR AI Cloud (Qwen3 inside Intel TDX enclave)  ← preferred for demo
  2. Anthropic Claude Sonnet 4                        ← fallback
  3. Plain message if both keys missing
"""

import os
import uuid
import tempfile
from datetime import datetime
from typing import Optional

from dotenv import load_dotenv
load_dotenv()

import traceback
from fastapi import FastAPI, File, Form, UploadFile, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from parser import parse_pdf, parse_excel
from chunker import chunk_transactions
from rules import run_all_rules
from metrics import compute_metrics
from tagger import tag_transactions, tag_account
from claude_analyzer import (
    generate_explanation,
    generate_benchmark,
    generate_health_score_explanation,
    compute_health_score,
)
from near_analyzer import generate_explanation_tee
from near_attestation import fetch_attestation


app = FastAPI(title="FlexiLoans Bank Statement Fraud Detector")

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    tb = traceback.format_exc()
    print(f"UNHANDLED ERROR: {exc}\n{tb}")
    return JSONResponse(
        status_code=500,
        content={"error": "internal_error", "message": str(exc), "traceback": tb},
    )

# ── CORS ──────────────────────────────────────────────────────────────────────
ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Env ───────────────────────────────────────────────────────────────────────
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
NEAR_AI_API_KEY = os.getenv("NEAR_AI_API_KEY", "")


@app.get("/")
def health():
    return {
        "status": "ok",
        "service": "fraud-detector",
        "tee_configured": bool(NEAR_AI_API_KEY),
        "claude_configured": bool(ANTHROPIC_API_KEY),
    }


@app.post("/analyze")
async def analyze(
    file: UploadFile = File(...),
    loan_date: Optional[str] = Form(None),
):
    """
    Analyze a bank statement PDF for fraud.

    Form fields:
      - file: PDF file (required)
      - loan_date: YYYY-MM-DD (optional — enables round-trip detection)

    Returns:
      JSON with score, verdict, explanation, findings, metrics, autotags,
      metadata, and tee (TEE attestation data).
    """
    # ── Validate ──────────────────────────────────────────────────────────────
    ALLOWED_EXTENSIONS = {".pdf", ".xlsx", ".xls"}
    ext = os.path.splitext(file.filename or "")[1].lower()
    if not file.filename or ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="Only PDF or Excel (.xlsx/.xls) files are accepted")

    parsed_loan_date: Optional[datetime] = None
    if loan_date:
        try:
            parsed_loan_date = datetime.strptime(loan_date, "%Y-%m-%d")
        except ValueError:
            raise HTTPException(status_code=400, detail="loan_date must be YYYY-MM-DD")

    # ── Temp file ─────────────────────────────────────────────────────────────
    tmp_path = os.path.join(tempfile.gettempdir(), f"stmt_{uuid.uuid4().hex}{ext}")

    try:
        contents = await file.read()
        with open(tmp_path, "wb") as f:
            f.write(contents)

        # ── Parse (PDF or Excel) ──────────────────────────────────────────────
        parsed = parse_pdf(tmp_path) if ext == ".pdf" else parse_excel(tmp_path)

        if parsed.get("error") == "scanned_pdf":
            return JSONResponse(status_code=422, content={
                "error": "scanned_pdf",
                "message": "PDF appears to be scanned or image-based. Upload a digital bank statement exported from internet banking.",
            })
        if parsed.get("error"):
            return JSONResponse(status_code=422, content={
                "error": "parse_error",
                "message": f"Could not parse PDF: {parsed['error']}",
            })

        transactions = parsed["transactions"]
        fonts = parsed["fonts"]
        metadata = parsed["metadata"]

        # ── Metrics ───────────────────────────────────────────────────────────
        metrics = compute_metrics(transactions)

        # ── Financial Health Score ────────────────────────────────────────────
        health_score = compute_health_score(metrics)

        # ── Rules ─────────────────────────────────────────────────────────────
        score, verdict, findings = run_all_rules(
            transactions=transactions,
            fonts=fonts,
            metadata=metadata,
            loan_date=parsed_loan_date,
            raw_text=parsed.get("raw_text", ""),
        )

        # ── Autotags ──────────────────────────────────────────────────────────
        all_flagged = set()
        for f in findings:
            if f.fired:
                all_flagged.update(f.flagged_transactions)

        tagged_transactions = tag_transactions(
            transactions=transactions,
            metrics=metrics,
            loan_date=parsed_loan_date,
            flagged_indices=all_flagged,
        )

        round_trip_fired = any(f.rule_id == "ROUND_TRIP" and f.fired for f in findings)
        account_tags = tag_account(
            tagged_transactions=tagged_transactions,
            score=score,
            metrics=metrics,
            round_trip_fired=round_trip_fired,
        )

        # ── Statement period string ────────────────────────────────────────────
        period_str = None
        if parsed.get("period_start") and parsed.get("period_end"):
            period_str = (
                f"{parsed['period_start'].strftime('%d %b %Y')} to "
                f"{parsed['period_end'].strftime('%d %b %Y')}"
            )

        # ── KMeans Chunking ───────────────────────────────────────────────────
        # Compresses N transactions → k cluster summaries for the Claude prompt.
        # Returns [] for <10 transactions → falls back to top-3 rule mode.
        cluster_summaries = chunk_transactions(
            transactions=transactions,
            flagged_indices=all_flagged,
            metrics=metrics,
        )

        # ── Two-Tier Decision: Claude only on REVIEW cases ────────────────────
        #
        #   PASS   (score < 25):  rules are clean → auto-approve, no Claude needed
        #   REJECT (score > 70):  rules are damning → auto-reject, no Claude needed
        #   REVIEW (score 25-70): ambiguous → Claude narrative + benchmark + health
        #
        # This caps Claude usage to ~20-30% of statements (REVIEW tier only),
        # reducing API cost by ~70-80% vs calling Claude on every statement.

        AUTO_REJECT_MSG = (
            "Multiple fraud indicators detected. "
            "Manual review required before any further processing."
        )

        explanation      = ""
        explanation_source = "rules_engine"
        benchmark: dict  = {}
        health_explanation: str = ""

        tee_data = {
            "available": False,
            "attestation_hash": None,
            "enclave_verified": False,
            "tee_type": "Intel TDX",
            "model_used": None,
            "error": "NEAR_AI_API_KEY not configured",
        }

        if verdict == "PASS":
            # Tier 1 — clean statement, no LLM call
            explanation        = ""
            explanation_source = "rules_engine"

        elif verdict == "REJECT":
            # Tier 1 — obviously fraudulent, no LLM call
            explanation        = AUTO_REJECT_MSG
            explanation_source = "rules_engine"

        else:
            # Tier 2 — REVIEW: ambiguous, needs Claude
            if NEAR_AI_API_KEY:
                tee_text, model_used = generate_explanation_tee(
                    score=score,
                    verdict=verdict,
                    findings=findings,
                    metrics=metrics,
                    account_tags=account_tags,
                    bank_name=parsed.get("bank_name"),
                    period=period_str,
                    loan_date=loan_date,
                    api_key=NEAR_AI_API_KEY,
                )
                attestation = fetch_attestation(NEAR_AI_API_KEY)
                if model_used and not tee_text.startswith("NEAR AI"):
                    explanation        = tee_text
                    explanation_source = "near_ai_tee"
                    tee_data = {**attestation, "model_used": model_used}
                else:
                    tee_data = {**attestation, "model_used": None, "error": tee_text}

            if not explanation and ANTHROPIC_API_KEY:
                explanation        = generate_explanation(
                    score=score,
                    verdict=verdict,
                    findings=findings,
                    metrics=metrics,
                    account_tags=account_tags,
                    bank_name=parsed.get("bank_name"),
                    period=period_str,
                    loan_date=loan_date,
                    api_key=ANTHROPIC_API_KEY,
                    cluster_summaries=cluster_summaries,   # KMeans compression
                )
                explanation_source = "claude"

            if not explanation:
                explanation        = "Configure NEAR_AI_API_KEY or ANTHROPIC_API_KEY for AI explanations."
                explanation_source = "none"

            # Haiku benchmark + health explanation — only on REVIEW
            if ANTHROPIC_API_KEY:
                benchmark = generate_benchmark(
                    bank_name=parsed.get("bank_name"),
                    avg_monthly_credit=metrics.get("avg_monthly_credit", 0),
                    months_covered=metrics.get("period_months", 1),
                    api_key=ANTHROPIC_API_KEY,
                )
                health_explanation = generate_health_score_explanation(
                    health_score=health_score,
                    metrics=metrics,
                    api_key=ANTHROPIC_API_KEY,
                )

        # ── Serialize ─────────────────────────────────────────────────────────
        serialized_findings = [
            {
                "rule": f.rule_id,
                "fired": f.fired,
                "weight": f.weight,
                "detail": f.detail,
                "flagged_count": len(f.flagged_transactions),
            }
            for f in findings
        ]

        autotag_transactions = [
            {
                "index": t["index"],
                "date_str": t["date_str"],
                "description": t["description"],
                "credit": t["credit"],
                "debit": t["debit"],
                "balance": t["balance"],
                "tags": t["tags"],
            }
            for t in tagged_transactions
        ]

        return {
            "score": score,
            "verdict": verdict,
            "explanation": explanation,
            "explanation_source": explanation_source,   # "near_ai_tee" | "claude" | "none"
            "findings": serialized_findings,
            "metrics": metrics,
            "health": {
                "score": health_score,
                "explanation": health_explanation,
                "benchmark": benchmark,
            },
            "autotags": {
                "account": account_tags,
                "transactions": autotag_transactions,
            },
            "metadata": {
                "bank_name": parsed.get("bank_name"),
                "account_number": parsed.get("account_number"),
                "period": period_str,
                "page_count": parsed.get("page_count", 0),
                "transaction_count": len(transactions),
                "alignment_note": parsed.get("alignment_note", "ok"),
            },
            "tee": tee_data,   # TEE attestation — the hackathon wow moment
        }

    finally:
        # Always delete — borrower data must never persist
        if os.path.exists(tmp_path):
            os.remove(tmp_path)

# FlexiLoans Bank Statement Fraud Detector

> **MTW 2026 Hackathon** — AI-powered fraud detection for MSME loan applications. Upload a borrower's bank statement (PDF or Excel), get a fraud score, AI explanation, financial health score, and per-transaction autotags in under 5 seconds.

---

## What It Does

MSME lenders in India manually review 50–200 page bank statements per loan application. Fraudsters exploit this by:
- Fabricating transactions to inflate apparent turnover
- Staging cash cycles to manufacture cash flow
- Window-dressing closing balances before applying
- Prepaying EMIs to hide existing debt burden

This system automates that review. A credit officer uploads a PDF or Excel statement, and within seconds receives a verdict — **PASS**, **REVIEW**, or **REJECT** — backed by specific rule findings, financial metrics, and (for ambiguous cases) a plain-English AI explanation from Claude Sonnet 4.

---

## Architecture

```
Upload (PDF / Excel)
        │
        ▼
   ┌─────────┐
   │  Parser  │  pdfplumber (PDF) / openpyxl (Excel)
   │          │  → transactions[], fonts[], metadata, bank_name, period
   └────┬─────┘
        │
        ▼
   ┌─────────┐
   │ Metrics  │  Compute financial summary
   │          │  → avg_monthly_credit, net_change, surplus_ratio, etc.
   └────┬─────┘
        │
        ▼
   ┌─────────┐
   │  Rules   │  13 India-specific fraud rules
   │  Engine  │  → score (0–100), verdict, findings[]
   └────┬─────┘
        │
   ┌────┴──────────────────────────────┐
   │  PASS (score < 25)   REJECT (> 70)│  ← No AI call. Auto verdict.
   └────┬──────────────────────────────┘
        │ REVIEW (score 25–70)
        ▼
   ┌─────────┐
   │ KMeans  │  Compress N transactions → 6 clusters → top 2 anomalous
   │ Chunker │  → cluster_summaries[] (~1,000 tokens regardless of size)
   └────┬─────┘
        │
        ▼
   ┌──────────────┐
   │ Claude Sonnet│  3-sentence credit officer narrative
   │ Claude Haiku │  Benchmark profile + health score explanation
   └────┬─────────┘
        │
        ▼
   ┌─────────┐
   │  Tagger  │  Per-transaction autotags + account-level tags
   └────┬─────┘
        │
        ▼
   JSON Response → React Frontend
```

---

## Two-Tier LLM Decision

The most important cost optimization. Claude is only called on **REVIEW** cases (~20–30% of statements):

| Score | Verdict | LLM Called? |
|-------|---------|-------------|
| < 25  | ✅ PASS   | No — rules are clean, auto-approve |
| 25–70 | ⚠️ REVIEW | **Yes** — ambiguous, needs narrative |
| > 70  | ❌ REJECT  | No — rules are damning, auto-reject |

This cuts AI spend by ~70–80% compared to running Claude on every statement.

---

## Rules Engine — 13 Fraud Rules

All rules are India/MSME-specific. Generic rules (font mismatch, round number clusters, metadata mismatch) were dropped — they're gameable and produce too many false positives on legitimate MSME statements.

| Rule | Weight | What It Detects |
|------|--------|----------------|
| `BALANCE_MATH` | 35 | Running balance arithmetic doesn't add up — statement was edited |
| `FUTURE_DATE` | 30 | Transactions dated in the future — impossible on a real statement |
| `DUPLICATE_TXN` | 20 | Same amount on same date — copy-paste fabrication |
| `SUDDEN_ACTIVATION` | 30 | <5 transactions in months 1–2, 4× more in months 5–6 — account activated just for this application |
| `CLOSING_BALANCE_INFLATION` | 35 | Last 3 weeks avg balance > 3× earlier period — window-dressing |
| `CASH_CYCLING` | 40 | Cash deposit >₹50K followed by similar withdrawal within 7 days, ≥2 cycles — manufactured turnover |
| `GST_TURNOVER_MISMATCH` | 35 | GSTIN present but implied turnover <₹20L, or turnover >₹40L with no GSTIN — inconsistent registration |
| `SALARY_STRUCTURING` | 25 | Credits in ₹1.5L–₹1.99L band across multiple months — splitting to stay below ₹2L TDS threshold |
| `VENDOR_SELF_TRANSFER` | 30 | Credits from narrations matching account holder name tokens — money recycled from own accounts |
| `EMI_GHOST` | 25 | Recurring debit in months 1–3 absent in months 4–6 — loan prepaid to hide debt before applying |
| `ROUND_TRIP` | 25 | Large pre-loan credit returned within 30 days — balance inflation before application (requires `loan_date`) |
| `RAPID_FUND_EXTRACTION` | 25 | ≥₹1L credited, ≥80% debited within 48 hours, ≥2 times — account is a pass-through, not a business |
| `NEGATIVE_BALANCE` | 20 | Any negative closing balance — overdraft or undisclosed liabilities |

**Score = sum of weights of all fired rules, capped at 100.**

---

## KMeans Transaction Chunker

MSME statements can have 1,000–3,000 transactions. Sending raw transactions to Claude is expensive and exceeds context limits. The chunker solves this:

**Step 1 — Feature extraction (7 features per transaction):**

| Feature | Description |
|---------|-------------|
| `log(amount)` | Log-scaled to prevent large values dominating |
| `is_credit` | 1 = credit, 0 = debit |
| `day_of_week` | Normalized 0–1 (Mon=0, Sun=1) |
| `is_cash` | Regex match on description (ATM, cash deposit, etc.) |
| `is_round_number` | Amount divisible by ₹1,000 |
| `balance_delta` | Change in balance from previous transaction |
| `relative_amount` | Amount ÷ avg monthly credit, capped at 10 |

All features are StandardScaler-normalized before clustering.

**Step 2 — KMeans (k=6):** Groups similar transactions using k-means++ initialization.

**Step 3 — Anomaly scoring per cluster:**
```
anomaly_score = (variance_component + centroid_unusualness + rule_overlap_ratio) / 3
```
- `variance_component` — intra-cluster std ÷ global std
- `centroid_unusualness` — distance of centroid from mean of all centroids
- `rule_overlap_ratio` — fraction of cluster members already flagged by rules

**Step 4 — Representative selection (4 per cluster):**
- 2 slots: rule-flagged transactions (highest signal)
- 2 slots: transactions farthest from cluster centroid (edge cases)

**Result:** Top 2 most anomalous clusters with 4 examples each are passed to Claude — roughly **1,000 tokens regardless of whether the statement has 50 or 5,000 transactions**.

---

## Financial Health Score

Formula-based score (0–100), no LLM required:

```
Surplus component   (40 pts) = (avg_credit - avg_debit) / avg_credit
Stability component (30 pts) = 1 - coefficient_of_variation(monthly_income)
Balance cushion     (30 pts) = min(1, closing_balance / avg_monthly_credit)
```

---

## API

### `POST /analyze`

**Request:** `multipart/form-data`

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `file` | File | ✅ | PDF or Excel (.xlsx/.xls) bank statement |
| `loan_date` | String | ❌ | `YYYY-MM-DD` — enables ROUND_TRIP detection |

**Response:**

```json
{
  "score": 45,
  "verdict": "REVIEW",
  "explanation": "3-sentence credit officer narrative from Claude Sonnet 4",
  "explanation_source": "claude",
  "findings": [
    {
      "rule": "CASH_CYCLING",
      "fired": true,
      "weight": 40,
      "detail": "2 cash deposit→withdrawal cycles detected...",
      "flagged_count": 4
    }
  ],
  "metrics": {
    "total_credits": 1200000,
    "total_debits": 980000,
    "avg_monthly_credit": 200000,
    "avg_monthly_debit": 163333,
    "largest_single_credit": 450000,
    "opening_balance": 85000,
    "closing_balance": 305000,
    "net_change": 220000,
    "period_months": 6.0
  },
  "health": {
    "score": 67,
    "explanation": "One-sentence health score explanation from Claude Haiku",
    "benchmark": {
      "avg_monthly_credit": 180000,
      "debit_credit_ratio": 0.78,
      "surplus_ratio": 0.22,
      "health_score": 61,
      "benchmark_label": "Typical approved borrower profile description"
    }
  },
  "autotags": {
    "account": ["#medium-risk", "#irregular-income", "#cash-deposit"],
    "transactions": [
      {
        "index": 12,
        "date_str": "15/03/2025",
        "description": "CASH DEP",
        "credit": 75000,
        "debit": null,
        "balance": 120000,
        "tags": ["#cash-deposit", "#large-credit", "#round-number"]
      }
    ]
  },
  "metadata": {
    "bank_name": "HDFC Bank",
    "account_number": "XXXXXX4521",
    "period": "01 Jan 2025 to 30 Jun 2025",
    "page_count": 8,
    "transaction_count": 312
  },
  "tee": {
    "available": false,
    "attestation_hash": null,
    "enclave_verified": false,
    "tee_type": "Intel TDX",
    "model_used": null,
    "error": "NEAR_AI_API_KEY not configured"
  }
}
```

### `GET /`

Health check. Returns `{ "status": "ok", "claude_configured": true, "tee_configured": false }`.

---

## Supported Banks

Parser detects: HDFC Bank, ICICI Bank, State Bank of India, Axis Bank, Kotak Mahindra Bank, Yes Bank, IndusInd Bank, Punjab National Bank, Canara Bank, Union Bank of India, Bank of Baroda, Bank of India.

Account numbers are automatically masked (last 4 digits shown: `XXXXXX4521`).

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| Backend API | FastAPI + Uvicorn |
| PDF Parsing | pdfplumber |
| Excel Parsing | openpyxl + pandas |
| ML Clustering | scikit-learn (KMeans), numpy |
| AI — Narrative | Claude Sonnet 4 (`claude-sonnet-4-6`) |
| AI — Utility | Claude Haiku 3.5 (`claude-3-5-haiku-20241022`) |
| TEE (optional) | NEAR AI Cloud — Intel TDX enclave |
| Frontend | React 18 + Vite |
| Runtime | Python 3.9+, Node 18+ |

---

## Local Setup

### Prerequisites
- Python 3.9+
- Node.js 18+

### Backend

```bash
cd fraud-detector/backend

# Create and activate virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env — add your ANTHROPIC_API_KEY

# Start server
uvicorn main:app --host 0.0.0.0 --port 8000
```

### Frontend

```bash
cd fraud-detector/frontend

# Install dependencies
npm install

# Configure environment
cp .env.local.example .env.local
# VITE_API_URL=http://localhost:8000  (already set)

# Start dev server
npm run dev
```

Open **http://localhost:5173**

### Environment Variables

**Backend `.env`:**

```env
ANTHROPIC_API_KEY=sk-ant-...        # Required for AI explanations
NEAR_AI_API_KEY=                    # Optional — TEE attestation via NEAR AI Cloud
ALLOWED_ORIGINS=http://localhost:5173,http://localhost:3000
```

**Frontend `.env.local`:**

```env
VITE_API_URL=http://localhost:8000
```

---

## API Cost Estimates

Claude is called only on REVIEW-tier statements (~25% of volume):

| Calls per REVIEW statement | Model | Approx Cost |
|---------------------------|-------|-------------|
| Main explanation (1 call) | Sonnet 4 | ~$0.0075 |
| Benchmark profile (1 call) | Haiku 3.5 | ~$0.0015 |
| Health explanation (1 call) | Haiku 3.5 | ~$0.0004 |
| **Total per REVIEW statement** | | **~$0.009** |

| Daily volume | REVIEW cases | Daily AI cost |
|-------------|-------------|--------------|
| 100 statements | ~25 | ~$0.23 |
| 500 statements | ~125 | ~$1.12 |
| 1,000 statements | ~250 | ~$2.25 |
| 10,000 statements | ~2,500 | ~$22.50 |

PASS and REJECT statements cost $0 in AI — the rules engine handles them entirely.

---

## Project Structure

```
fraud-detector/
├── backend/
│   ├── main.py              # FastAPI app, /analyze endpoint, orchestration logic
│   ├── parser.py            # PDF (pdfplumber) + Excel (openpyxl) parsers
│   ├── rules.py             # 13 fraud detection rules, scoring, verdict
│   ├── metrics.py           # Financial metrics computation
│   ├── chunker.py           # KMeans transaction compression for Claude prompts
│   ├── tagger.py            # Per-transaction and account-level autotagger
│   ├── claude_analyzer.py   # Claude Sonnet 4 + Haiku API calls, health score
│   ├── near_analyzer.py     # NEAR AI TEE inference (optional)
│   ├── near_attestation.py  # Intel TDX attestation fetch
│   ├── requirements.txt
│   └── .env                 # ANTHROPIC_API_KEY, NEAR_AI_API_KEY
└── frontend/
    ├── src/
    │   ├── App.jsx          # Single-page React UI
    │   └── main.jsx
    ├── vite.config.js       # Vite + proxy config
    ├── package.json
    └── .env.local           # VITE_API_URL
```

---

## Limitations

- **Scanned PDFs not supported.** Statement must be a digital export from internet banking — not a photograph or scanned image. The parser detects scanned PDFs and returns a 422 with a clear message.
- **Parser accuracy varies by bank.** Table structure differs across HDFC, SBI, ICICI, etc. The parser uses regex fallback when table extraction fails, but unusual layouts may yield fewer parsed transactions.
- **ROUND_TRIP rule requires loan date.** Pass `loan_date` in the request body for this rule to fire.
- **VENDOR_SELF_TRANSFER requires account name.** The rule extracts the account holder name from the PDF text. If the name isn't present in a parseable pattern, the check is skipped.

---

## NEAR AI TEE (Optional)

When `NEAR_AI_API_KEY` is configured, the AI explanation runs inside an **Intel TDX trusted execution environment** on NEAR AI Cloud. The enclave produces a cryptographic attestation hash — proof that the borrower's raw financial data was never readable by the server operator or NEAR AI's infrastructure.

Configure `NEAR_AI_API_KEY` in `backend/.env` to enable. The frontend displays the attestation fingerprint and enclave verification status in the TEE panel.

Without the key, the system falls back to direct Anthropic Claude API calls.

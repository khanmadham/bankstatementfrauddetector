"""
parser.py — Bank statement extraction via pdfplumber (PDF) and openpyxl (Excel).
Extracts transactions, fonts, metadata, account info, statement period.
Both parse_pdf() and parse_excel() return identical dict schemas.
"""

import re
import pdfplumber
import openpyxl
from datetime import datetime
from typing import Optional


# ── Date patterns commonly found in Indian bank statements ────────────────────
DATE_PATTERNS = [
    r"\b(\d{2}[/-]\d{2}[/-]\d{4})\b",   # DD/MM/YYYY or DD-MM-YYYY
    r"\b(\d{2}[/-]\d{2}[/-]\d{2})\b",   # DD/MM/YY
    r"\b(\d{2}\s+\w{3}\s+\d{4})\b",     # 15 Nov 2025
    r"\b(\d{4}-\d{2}-\d{2})\b",          # YYYY-MM-DD
]

BANK_KEYWORDS = {
    "HDFC": "HDFC Bank",
    "ICICI": "ICICI Bank",
    "SBI": "State Bank of India",
    "AXIS": "Axis Bank",
    "KOTAK": "Kotak Mahindra Bank",
    "YES BANK": "Yes Bank",
    "INDUSIND": "IndusInd Bank",
    "PNB": "Punjab National Bank",
    "CANARA": "Canara Bank",
    "UNION": "Union Bank of India",
    "BOB": "Bank of Baroda",
    "BOI": "Bank of India",
}

AMOUNT_RE = re.compile(r"[\d,]+\.?\d{0,2}")
ACCOUNT_RE = re.compile(r"(?:A/C|Account|Acc\.?\s*No\.?)[:\s]*([X*\d]{4,20})", re.IGNORECASE)

BALANCE_TOLERANCE = 1.0   # ₹1 rounding tolerance for balance math checks


def parse_amount(raw: str) -> Optional[float]:
    """Clean and convert an amount string to float."""
    if not raw:
        return None
    cleaned = raw.replace(",", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date(raw: str) -> Optional[datetime]:
    """Try multiple date formats, return datetime or None."""
    formats = [
        "%d/%m/%Y", "%d-%m-%Y",
        "%d/%m/%y", "%d-%m-%y",
        "%d %b %Y", "%d %B %Y",
        "%Y-%m-%d",
        "%d/%b/%Y",
    ]
    raw = raw.strip()
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def extract_dates_from_text(text: str) -> list[datetime]:
    """Extract all dates found in raw text."""
    dates = []
    for pattern in DATE_PATTERNS:
        for match in re.finditer(pattern, text):
            dt = parse_date(match.group(1))
            if dt:
                dates.append(dt)
    return dates


def detect_bank(text: str) -> Optional[str]:
    """Keyword-match bank name from statement text."""
    upper = text.upper()
    for keyword, full_name in BANK_KEYWORDS.items():
        if keyword in upper:
            return full_name
    return None


def extract_account_number(text: str) -> Optional[str]:
    """Extract and mask account number (last 4 digits shown)."""
    match = ACCOUNT_RE.search(text)
    if match:
        raw = match.group(1)
        digits = re.sub(r"[^0-9]", "", raw)
        if len(digits) >= 4:
            return "X" * (len(digits) - 4) + digits[-4:]
    return None


def extract_transactions_from_table(table: list[list]) -> list[dict]:
    """
    Attempt to parse a pdfplumber table into transaction rows.
    Looks for columns: date, description, debit, credit, balance.
    Returns list of transaction dicts.
    """
    if not table or len(table) < 2:
        return []

    header = [str(cell).lower().strip() if cell else "" for cell in table[0]]

    # Map column indices
    col_map = {}
    for i, h in enumerate(header):
        if any(k in h for k in ["date", "dt", "txn date", "value date"]):
            col_map.setdefault("date", i)
        elif any(k in h for k in ["narration", "description", "particulars", "details", "remarks"]):
            col_map.setdefault("description", i)
        elif any(k in h for k in ["debit", "withdrawal", "dr", "withdraw"]):
            col_map.setdefault("debit", i)
        elif any(k in h for k in ["credit", "deposit", "cr"]):
            col_map.setdefault("credit", i)
        elif any(k in h for k in ["balance", "closing", "bal"]):
            col_map.setdefault("balance", i)

    transactions = []
    for row in table[1:]:
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue

        def get(key):
            idx = col_map.get(key)
            if idx is not None and idx < len(row) and row[idx]:
                return str(row[idx]).strip()
            return None

        date_str = get("date")
        dt = parse_date(date_str) if date_str else None
        description = get("description") or ""
        debit = parse_amount(get("debit") or "")
        credit = parse_amount(get("credit") or "")
        balance = parse_amount(get("balance") or "")

        # Skip rows that have no meaningful financial data
        if debit is None and credit is None and balance is None:
            continue

        transactions.append({
            "date": dt,
            "date_str": date_str or "",
            "description": description,
            "debit": debit,
            "credit": credit,
            "balance": balance,
        })

    return transactions


def extract_transactions_from_text(text: str) -> list[dict]:
    """
    Fallback: regex-based extraction for PDFs where table parsing fails.
    Looks for lines matching: date ... amount ... amount ... balance
    """
    transactions = []
    # Pattern: date, then text, then optional amounts, then balance
    line_pattern = re.compile(
        r"(\d{2}[/\-]\d{2}[/\-]\d{2,4}|\d{2}\s+\w{3}\s+\d{4})"  # date
        r"(.{5,60}?)"                                               # description
        r"([\d,]+\.\d{2})?\s*"                                     # debit (optional)
        r"([\d,]+\.\d{2})?\s*"                                     # credit (optional)
        r"([\d,]+\.\d{2})"                                         # balance
    )
    for match in line_pattern.finditer(text):
        dt = parse_date(match.group(1))
        transactions.append({
            "date": dt,
            "date_str": match.group(1),
            "description": match.group(2).strip(),
            "debit": parse_amount(match.group(3)),
            "credit": parse_amount(match.group(4)),
            "balance": parse_amount(match.group(5)),
        })
    return transactions


def _verify_balance_math(transactions: list[dict]) -> tuple[int, int]:
    """
    Check consecutive-row balance arithmetic:
      prev_balance - debit + credit ≈ curr_balance  (within BALANCE_TOLERANCE)

    Returns (passing_pairs, total_checkable_pairs).
    Pairs where either balance is None are skipped.
    """
    passing = total = 0
    for i in range(1, len(transactions)):
        pb = transactions[i - 1].get("balance")
        cb = transactions[i].get("balance")
        if pb is None or cb is None:
            continue
        dr = transactions[i].get("debit") or 0.0
        cr = transactions[i].get("credit") or 0.0
        total += 1
        if abs((pb - dr + cr) - cb) <= BALANCE_TOLERANCE:
            passing += 1
    return passing, total


def _fix_single_amount_rows(transactions: list[dict]) -> list[dict]:
    """
    For rows with exactly ONE of (debit, credit) set, use the previous row's balance
    to decide direction.  If the assigned column makes the balance math fail but the
    other column would make it pass, swap that row's amount to the correct column.

    This fixes the regex-fallback mis-assignment where a credit-only transaction
    lands in the debit column because the regex captures amounts left-to-right.

    Returns a new list; originals are not mutated.
    """
    result = []
    for i, tx in enumerate(transactions):
        dr = tx.get("debit")
        cr = tx.get("credit")
        cb = tx.get("balance")
        pb = transactions[i - 1].get("balance") if i > 0 else None

        if pb is not None and cb is not None:
            if dr is not None and cr is None:
                # Only debit set — verify: pb - dr ≈ cb
                if abs((pb - dr) - cb) > BALANCE_TOLERANCE:
                    # Wrong direction — treat as credit if that fits
                    if abs((pb + dr) - cb) <= BALANCE_TOLERANCE:
                        tx = {**tx, "debit": None, "credit": dr}
            elif cr is not None and dr is None:
                # Only credit set — verify: pb + cr ≈ cb
                if abs((pb + cr) - cb) > BALANCE_TOLERANCE:
                    # Wrong direction — treat as debit if that fits
                    if abs((pb - cr) - cb) <= BALANCE_TOLERANCE:
                        tx = {**tx, "credit": None, "debit": cr}

        result.append(tx)
    return result


def _auto_fix_alignment(transactions: list[dict]) -> tuple[list[dict], str]:
    """
    Post-parse alignment guard.  Runs in three stages:

      Stage 1 — single-amount row fix: for rows with only one of debit/credit set,
                 use balance delta to assign to the correct column.
      Stage 2 — global debit/credit swap: if most rows still fail after stage 1,
                 try swapping ALL debit↔credit values (handles PDFs where the
                 table parser mapped the columns backwards).
      Stage 3 — return best candidate.

    Returns:
      (corrected_transactions, alignment_note)
      alignment_note values:
        "ok"                    — ≥95 % of pairs pass, no action needed
        "single_row_fixed"      — stage 1 improved alignment to ≥80 %
        "swapped_debit_credit"  — global swap improved alignment to ≥80 %
        "partial:<n>/<t>"       — best we could do, <n> of <t> pairs pass
        "no_balance_data"       — no consecutive rows with balance → cannot verify
    """
    if not transactions:
        return transactions, "ok"

    # Stage 1: single-amount row direction fix
    fixed = _fix_single_amount_rows(transactions)
    pass_fixed, total = _verify_balance_math(fixed)
    pass_orig, _ = _verify_balance_math(transactions)

    if total == 0:
        return fixed, "no_balance_data"

    # Choose the better of original vs stage-1
    if pass_fixed >= pass_orig:
        best, best_pass = fixed, pass_fixed
    else:
        best, best_pass = transactions, pass_orig

    best_rate = best_pass / total

    if best_rate >= 0.95:
        note = "ok" if best_pass == pass_orig else "single_row_fixed"
        return best, note

    if best_rate >= 0.80:
        return best, "single_row_fixed"

    # Stage 2: global debit↔credit swap
    swapped = [{**tx, "debit": tx.get("credit"), "credit": tx.get("debit")} for tx in best]
    pass_swapped, _ = _verify_balance_math(swapped)
    swap_rate = pass_swapped / total

    if swap_rate > best_rate and swap_rate >= 0.80:
        return swapped, "swapped_debit_credit"

    # Stage 3: return whichever candidate had the highest pass rate
    if swap_rate > best_rate:
        return swapped, f"partial:{pass_swapped}/{total}"
    return best, f"partial:{best_pass}/{total}"


def parse_pdf(file_path: str) -> dict:
    """
    Main parser. Extracts all data from a bank statement PDF.

    Returns:
        {
            "transactions": [...],
            "fonts": [...],
            "metadata": {...},
            "bank_name": str | None,
            "account_number": str | None,
            "period_start": datetime | None,
            "period_end": datetime | None,
            "page_count": int,
            "raw_text": str,
            "error": str | None,   # set if scanned PDF or parse failure
        }
    """
    result = {
        "transactions": [],
        "fonts": [],
        "metadata": {},
        "bank_name": None,
        "account_number": None,
        "period_start": None,
        "period_end": None,
        "page_count": 0,
        "raw_text": "",
        "error": None,
        "alignment_note": "ok",
    }

    try:
        with pdfplumber.open(file_path) as pdf:
            result["page_count"] = len(pdf.pages)

            # ── Metadata ──────────────────────────────────────────────────────
            if pdf.metadata:
                result["metadata"] = {k: str(v) for k, v in pdf.metadata.items()}

            full_text = ""
            all_fonts = set()
            all_transactions = []

            for page in pdf.pages:
                page_text = page.extract_text() or ""
                full_text += page_text + "\n"

                # Collect font names
                if hasattr(page, "chars"):
                    for char in page.chars:
                        font = char.get("fontname", "")
                        if font:
                            # Normalize: strip variant suffixes like +Bold, -BoldItalic
                            base_font = re.split(r"[+\-]", font)[-1]
                            all_fonts.add(base_font)

                # Try table extraction first
                tables = page.extract_tables()
                for table in tables:
                    txns = extract_transactions_from_table(table)
                    all_transactions.extend(txns)

            result["raw_text"] = full_text
            result["fonts"] = sorted(all_fonts)

            # ── Scanned PDF detection ─────────────────────────────────────────
            if not full_text.strip():
                result["error"] = "scanned_pdf"
                return result

            # ── Fallback text extraction if tables gave nothing ───────────────
            if not all_transactions:
                all_transactions = extract_transactions_from_text(full_text)

            # ── Deduplicate transactions (same date+description+amounts) ──────
            seen = set()
            unique_txns = []
            for t in all_transactions:
                key = (t["date_str"], t["description"][:30], t["debit"], t["credit"], t["balance"])
                if key not in seen:
                    seen.add(key)
                    unique_txns.append(t)

            # ── Alignment & balance verification ─────────────────────────────
            corrected, alignment_note = _auto_fix_alignment(unique_txns)
            result["transactions"] = corrected
            result["alignment_note"] = alignment_note

            # ── Bank name ─────────────────────────────────────────────────────
            result["bank_name"] = detect_bank(full_text)

            # ── Account number ────────────────────────────────────────────────
            result["account_number"] = extract_account_number(full_text)

            # ── Statement period ──────────────────────────────────────────────
            # Use corrected transaction dates; fallback to text scan
            tx_dates = [t["date"] for t in corrected if t["date"] is not None]
            if tx_dates:
                result["period_start"] = min(tx_dates)
                result["period_end"] = max(tx_dates)
            else:
                text_dates = extract_dates_from_text(full_text)
                if text_dates:
                    result["period_start"] = min(text_dates)
                    result["period_end"] = max(text_dates)

    except Exception as e:
        result["error"] = f"parse_error: {str(e)}"

    return result


# ── Excel helpers ─────────────────────────────────────────────────────────────

def _cell_to_str(cell_value) -> Optional[str]:
    """Normalise an openpyxl cell value to a plain string for reuse with parse_amount/parse_date."""
    if cell_value is None:
        return None
    if isinstance(cell_value, datetime):
        return cell_value.strftime("%d/%m/%Y")
    if isinstance(cell_value, (int, float)):
        return str(cell_value)
    return str(cell_value).strip() or None


def parse_excel(file_path: str) -> dict:
    """
    Parse an .xlsx or .xls bank statement via openpyxl.
    Returns the IDENTICAL dict schema as parse_pdf().

    Strategy:
      1. Open workbook (read_only=True, data_only=True)
      2. Pick sheet with the most rows as the statement sheet
      3. First non-empty row is the header → build col_map same as extract_transactions_from_table()
      4. For each data row: extract date, description, debit, credit, balance
      5. Build raw_text from all cell strings for detect_bank() / extract_account_number()
      6. Same dedup logic as parse_pdf()
    """
    result = {
        "transactions": [],
        "fonts": [],          # not applicable for Excel
        "metadata": {},
        "bank_name": None,
        "account_number": None,
        "period_start": None,
        "period_end": None,
        "page_count": 0,
        "raw_text": "",
        "error": None,
        "alignment_note": "ok",
    }

    try:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
        result["page_count"] = len(wb.sheetnames)
        result["metadata"] = {"sheets": ", ".join(wb.sheetnames)}

        # Pick sheet with most rows
        best_sheet = None
        best_row_count = 0
        for name in wb.sheetnames:
            ws = wb[name]
            # max_row can be None for empty sheets
            row_count = ws.max_row or 0
            if row_count > best_row_count:
                best_row_count = row_count
                best_sheet = ws

        if best_sheet is None or best_row_count == 0:
            return result  # empty workbook — return zeroed result, no error

        # Collect all rows into list (read_only sheets are generators)
        all_rows = list(best_sheet.iter_rows(values_only=True))

        if not all_rows:
            return result

        # ── Header detection ──────────────────────────────────────────────────
        # Find first row that has at least 3 non-None cells (the header row)
        header_idx = 0
        for i, row in enumerate(all_rows):
            non_null = sum(1 for c in row if c is not None)
            if non_null >= 3:
                header_idx = i
                break

        header = [str(c).lower().strip() if c is not None else "" for c in all_rows[header_idx]]

        # Build col_map using same keywords as extract_transactions_from_table()
        col_map: dict = {}
        for i, h in enumerate(header):
            if any(k in h for k in ["date", "dt", "txn date", "value date"]):
                col_map.setdefault("date", i)
            elif any(k in h for k in ["narration", "description", "particulars", "details", "remarks"]):
                col_map.setdefault("description", i)
            elif any(k in h for k in ["debit", "withdrawal", "dr", "withdraw"]):
                col_map.setdefault("debit", i)
            elif any(k in h for k in ["credit", "deposit", "cr"]):
                col_map.setdefault("credit", i)
            elif any(k in h for k in ["balance", "closing", "bal"]):
                col_map.setdefault("balance", i)

        # ── Parse data rows ───────────────────────────────────────────────────
        raw_text_parts = []
        all_transactions = []

        for row in all_rows[header_idx + 1:]:
            if not row or all(c is None for c in row):
                continue

            def get_col(key):
                idx = col_map.get(key)
                if idx is not None and idx < len(row):
                    return row[idx]
                return None

            # Collect raw_text for keyword search
            raw_text_parts.append(" ".join(
                str(c) for c in row if c is not None
            ))

            date_raw = get_col("date")
            description = _cell_to_str(get_col("description")) or ""
            debit_raw   = get_col("debit")
            credit_raw  = get_col("credit")
            balance_raw = get_col("balance")

            # Date: openpyxl returns datetime natively for date cells
            dt = None
            if isinstance(date_raw, datetime):
                dt = date_raw
            elif date_raw is not None:
                dt = parse_date(_cell_to_str(date_raw) or "")

            debit   = debit_raw   if isinstance(debit_raw,   float) else parse_amount(_cell_to_str(debit_raw)   or "")
            credit  = credit_raw  if isinstance(credit_raw,  float) else parse_amount(_cell_to_str(credit_raw)  or "")
            balance = balance_raw if isinstance(balance_raw, float) else parse_amount(_cell_to_str(balance_raw) or "")

            # Skip rows with no financial data
            if debit is None and credit is None and balance is None:
                continue

            all_transactions.append({
                "date":        dt,
                "date_str":    _cell_to_str(date_raw) or "",
                "description": description,
                "debit":       debit,
                "credit":      credit,
                "balance":     balance,
            })

        result["raw_text"] = "\n".join(raw_text_parts)

        # ── Deduplication (same logic as parse_pdf) ───────────────────────────
        seen = set()
        unique_txns = []
        for t in all_transactions:
            key = (t["date_str"], t["description"][:30], t["debit"], t["credit"], t["balance"])
            if key not in seen:
                seen.add(key)
                unique_txns.append(t)

        # ── Alignment & balance verification ─────────────────────────────────
        corrected, alignment_note = _auto_fix_alignment(unique_txns)
        result["transactions"]  = corrected
        result["alignment_note"] = alignment_note

        # ── Bank name & account number (reuse existing helpers) ───────────────
        result["bank_name"]       = detect_bank(result["raw_text"])
        result["account_number"]  = extract_account_number(result["raw_text"])

        # ── Statement period ──────────────────────────────────────────────────
        tx_dates = [t["date"] for t in corrected if t["date"] is not None]
        if tx_dates:
            result["period_start"] = min(tx_dates)
            result["period_end"]   = max(tx_dates)
        else:
            text_dates = extract_dates_from_text(result["raw_text"])
            if text_dates:
                result["period_start"] = min(text_dates)
                result["period_end"]   = max(text_dates)

        wb.close()

    except Exception as e:
        result["error"] = f"parse_error: {str(e)}"

    return result

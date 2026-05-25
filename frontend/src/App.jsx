import { useState, useRef } from "react";

const API_URL = "";

// ── Color constants ────────────────────────────────────────────────────────
const COLORS = {
  pass: "#00e5a0",
  review: "#ffcc00",
  reject: "#ff4444",
  bg: "#0a0a0f",
  surface: "#111118",
  surfaceAlt: "#16161f",
  border: "#2a2a35",
  muted: "#6b6b80",
  text: "#e8e8f0",
  textDim: "#9898b0",
  green: "#00e5a0",
};

// ── Tag color map ──────────────────────────────────────────────────────────
const TAG_COLOR = (tag) => {
  const red = ["#high-risk", "#round-trip-detected", "#pre-loan-inflation", "#round-trip", "#duplicate", "#future-dated", "#pre-loan-inflow"];
  const yellow = ["#medium-risk", "#balance-spike-detected", "#irregular-income", "#large-credit", "#large-debit", "#balance-spike", "#loan-related"];
  const green = ["#low-risk", "#stable-income", "#salary-detected", "#salary", "#recurring-payment"];
  const blue = ["#self-transfer", "#cash-deposit", "#cash-withdrawal", "#round-number"];

  if (red.includes(tag)) return { bg: "#ff44441a", color: "#ff6666", border: "#ff44443a" };
  if (yellow.includes(tag)) return { bg: "#ffcc001a", color: "#ffdd44", border: "#ffcc003a" };
  if (green.includes(tag)) return { bg: "#00e5a01a", color: "#00e5a0", border: "#00e5a03a" };
  if (blue.includes(tag)) return { bg: "#4488ff1a", color: "#88aaff", border: "#4488ff3a" };
  return { bg: "#ffffff0d", color: "#aaaacc", border: "#ffffff1a" };
};

// ── Format INR ─────────────────────────────────────────────────────────────
const inr = (v) => {
  if (v == null || v === 0) return "—";
  return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(v);
};

// ── Components ─────────────────────────────────────────────────────────────
const TagPill = ({ tag }) => {
  const c = TAG_COLOR(tag);
  return (
    <span style={{
      display: "inline-block",
      padding: "2px 8px",
      borderRadius: 4,
      fontSize: 11,
      fontWeight: 600,
      fontFamily: "monospace",
      background: c.bg,
      color: c.color,
      border: `1px solid ${c.border}`,
      marginRight: 4,
      marginBottom: 4,
    }}>
      {tag}
    </span>
  );
};

const Panel = ({ title, children, accent }) => (
  <div style={{
    background: COLORS.surface,
    border: `1px solid ${accent || COLORS.border}`,
    borderRadius: 10,
    padding: "20px 24px",
    marginBottom: 16,
  }}>
    {title && (
      <div style={{
        fontSize: 11,
        fontWeight: 700,
        letterSpacing: "0.12em",
        color: COLORS.muted,
        textTransform: "uppercase",
        marginBottom: 14,
      }}>
        {title}
      </div>
    )}
    {children}
  </div>
);

const MetricCell = ({ label, value, highlight }) => (
  <div style={{
    background: COLORS.surfaceAlt,
    border: `1px solid ${COLORS.border}`,
    borderRadius: 8,
    padding: "14px 16px",
  }}>
    <div style={{ fontSize: 11, color: COLORS.muted, marginBottom: 6, textTransform: "uppercase", letterSpacing: "0.1em" }}>
      {label}
    </div>
    <div style={{ fontSize: 18, fontWeight: 700, color: highlight || COLORS.text, fontFamily: "monospace" }}>
      {value}
    </div>
  </div>
);

const RuleRow = ({ finding }) => {
  const fired = finding.fired;
  return (
    <div style={{
      display: "flex",
      alignItems: "flex-start",
      gap: 12,
      padding: "10px 0",
      borderBottom: `1px solid ${COLORS.border}`,
    }}>
      <span style={{ fontSize: 16, minWidth: 20 }}>{fired ? "✗" : "✓"}</span>
      <div style={{ flex: 1 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 2 }}>
          <span style={{
            fontFamily: "monospace",
            fontSize: 12,
            fontWeight: 700,
            color: fired ? COLORS.reject : COLORS.pass,
          }}>
            {finding.rule}
          </span>
          {fired && (
            <span style={{
              fontSize: 10,
              background: "#ff44441a",
              color: "#ff6666",
              border: "1px solid #ff44443a",
              borderRadius: 3,
              padding: "1px 5px",
              fontWeight: 700,
            }}>
              +{finding.weight}
            </span>
          )}
        </div>
        <div style={{ fontSize: 12, color: COLORS.textDim, lineHeight: 1.5 }}>
          {finding.detail}
        </div>
      </div>
    </div>
  );
};

// ── Main App ───────────────────────────────────────────────────────────────
export default function App() {
  const [file, setFile] = useState(null);
  const [loanDate, setLoanDate] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const [showAllTx, setShowAllTx] = useState(false);
  const fileInputRef = useRef(null);

  const handleFileChange = (e) => {
    const f = e.target.files?.[0];
    if (f) { setFile(f); setResult(null); setError(null); }
  };

  const handleDrop = (e) => {
    e.preventDefault();
    const f = e.dataTransfer.files?.[0];
    const ALLOWED_TYPES = ["application/pdf", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/vnd.ms-excel"];
    if (f && ALLOWED_TYPES.includes(f.type)) { setFile(f); setResult(null); setError(null); }
  };

  const handleAnalyze = async () => {
    if (!file) return;
    setLoading(true);
    setError(null);
    setResult(null);

    const form = new FormData();
    form.append("file", file);
    if (loanDate) form.append("loan_date", loanDate);

    try {
      const res = await fetch(`${API_URL}/analyze`, { method: "POST", body: form });
      const text = await res.text();
      let data;
      try { data = JSON.parse(text); }
      catch { setError(`Server error (${res.status}): ${text.slice(0, 300)}`); setLoading(false); return; }
      if (!res.ok) {
        setError(data.message || data.detail || data.error || `Error ${res.status}`);
      } else {
        setResult(data);
      }
    } catch (e) {
      setError(`Network error: ${e.message}`);
    } finally {
      setLoading(false);
    }
  };

  const verdictColor = result
    ? result.verdict === "PASS" ? COLORS.pass
    : result.verdict === "REVIEW" ? COLORS.review
    : COLORS.reject
    : COLORS.muted;

  const taggedOnly = result?.autotags?.transactions?.filter(t => t.tags?.length > 0) || [];
  const allTxns = result?.autotags?.transactions || [];
  const displayedTxns = showAllTx ? allTxns : taggedOnly;

  return (
    <div style={{
      minHeight: "100vh",
      background: COLORS.bg,
      color: COLORS.text,
      fontFamily: "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif",
      padding: "0 0 60px",
    }}>
      {/* ── Header ── */}
      <div style={{
        borderBottom: `1px solid ${COLORS.border}`,
        padding: "14px 32px",
        display: "flex",
        alignItems: "center",
        gap: 12,
      }}>
        <span style={{
          fontFamily: "monospace",
          fontSize: 12,
          color: COLORS.green,
          fontWeight: 700,
          letterSpacing: "0.08em",
        }}>
          FLEXILOANS // MTW 2026
        </span>
        <span style={{ color: COLORS.border }}>|</span>
        <span style={{ color: COLORS.muted, fontSize: 12 }}>Bank Statement Fraud Detector</span>
      </div>

      <div style={{ maxWidth: 820, margin: "0 auto", padding: "40px 24px 0" }}>
        {/* ── H1 ── */}
        <h1 style={{
          fontSize: 28,
          fontWeight: 800,
          marginBottom: 8,
          color: COLORS.text,
          letterSpacing: "-0.02em",
        }}>
          Bank Statement Fraud Detector
        </h1>
        <p style={{ color: COLORS.muted, fontSize: 14, marginBottom: 32 }}>
          Upload a borrower's bank statement PDF. Get a fraud score, AI explanation, financial metrics, and autotags in under 5 seconds.
        </p>

        {/* ── Panel 1: Upload ── */}
        <Panel title="Upload Statement">
          {/* Drop zone */}
          <div
            onClick={() => fileInputRef.current?.click()}
            onDrop={handleDrop}
            onDragOver={(e) => e.preventDefault()}
            style={{
              border: `2px dashed ${file ? COLORS.green : COLORS.border}`,
              borderRadius: 8,
              padding: "28px 20px",
              textAlign: "center",
              cursor: "pointer",
              background: file ? "#00e5a008" : "transparent",
              transition: "all 0.2s",
              marginBottom: 16,
            }}
          >
            <div style={{ fontSize: 28, marginBottom: 8 }}>📄</div>
            {file ? (
              <div>
                <div style={{ color: COLORS.green, fontWeight: 600, fontSize: 14 }}>{file.name}</div>
                <div style={{ color: COLORS.muted, fontSize: 12, marginTop: 4 }}>
                  {(file.size / 1024).toFixed(1)} KB · Click to change
                </div>
              </div>
            ) : (
              <div>
                <div style={{ color: COLORS.text, fontSize: 14, fontWeight: 500 }}>
                  Drop PDF here or click to select
                </div>
                <div style={{ color: COLORS.muted, fontSize: 12, marginTop: 4 }}>
                  Digital bank statements only (not scanned)
                </div>
              </div>
            )}
          </div>
          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,.xlsx,.xls"
            style={{ display: "none" }}
            onChange={handleFileChange}
          />

          {/* Loan date */}
          <div style={{ display: "flex", gap: 12, alignItems: "flex-end" }}>
            <div style={{ flex: 1 }}>
              <label style={{ display: "block", fontSize: 12, color: COLORS.muted, marginBottom: 6, fontWeight: 600, textTransform: "uppercase", letterSpacing: "0.08em" }}>
                Loan Application Date <span style={{ color: COLORS.muted, fontWeight: 400 }}>(optional — enables round-trip detection)</span>
              </label>
              <input
                type="date"
                value={loanDate}
                onChange={(e) => setLoanDate(e.target.value)}
                style={{
                  width: "100%",
                  background: COLORS.surfaceAlt,
                  border: `1px solid ${COLORS.border}`,
                  borderRadius: 6,
                  padding: "10px 12px",
                  color: COLORS.text,
                  fontSize: 14,
                  outline: "none",
                  boxSizing: "border-box",
                  colorScheme: "dark",
                }}
              />
            </div>

            <button
              onClick={handleAnalyze}
              disabled={!file || loading}
              style={{
                padding: "10px 28px",
                borderRadius: 6,
                border: "none",
                cursor: file && !loading ? "pointer" : "not-allowed",
                background: file && !loading ? COLORS.green : COLORS.border,
                color: file && !loading ? "#000" : COLORS.muted,
                fontWeight: 700,
                fontSize: 14,
                transition: "all 0.2s",
                whiteSpace: "nowrap",
                minWidth: 120,
              }}
            >
              {loading ? "Analyzing…" : "Analyze"}
            </button>
          </div>

          {error && (
            <div style={{
              marginTop: 12,
              padding: "10px 14px",
              background: "#ff44441a",
              border: "1px solid #ff44443a",
              borderRadius: 6,
              color: "#ff6666",
              fontSize: 13,
            }}>
              {error}
            </div>
          )}
        </Panel>

        {/* ── Results ── */}
        {result && (
          <>
            {/* ── Panel 2: Verdict Banner ── */}
            <div style={{
              background: `${verdictColor}12`,
              border: `1.5px solid ${verdictColor}40`,
              borderRadius: 10,
              padding: "20px 24px",
              marginBottom: 16,
              display: "flex",
              alignItems: "center",
              gap: 20,
            }}>
              <div style={{
                fontSize: 32,
                fontWeight: 900,
                color: verdictColor,
                fontFamily: "monospace",
                letterSpacing: "0.05em",
              }}>
                {result.verdict}
              </div>
              <div>
                <div style={{ fontSize: 42, fontWeight: 900, color: verdictColor, lineHeight: 1, fontFamily: "monospace" }}>
                  {result.score}
                  <span style={{ fontSize: 20, fontWeight: 400, color: `${verdictColor}88` }}>/100</span>
                </div>
                <div style={{ color: COLORS.muted, fontSize: 12, marginTop: 4 }}>
                  {result.metadata?.bank_name || "Bank unknown"} ·{" "}
                  {result.metadata?.period || "Period unknown"} ·{" "}
                  {result.metadata?.transaction_count ?? 0} transactions · {result.metadata?.page_count ?? 0} pages
                </div>
              </div>
            </div>

            {/* ── Panel 3: AI Analysis ── */}
            <Panel title="AI Analysis">
              <p style={{ fontSize: 14, lineHeight: 1.7, color: COLORS.text, margin: 0 }}>
                {result.explanation}
              </p>
            </Panel>

            {/* ── Panel 4: Financial Metrics ── */}
            <Panel title="Financial Metrics">
              <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 10 }}>
                <MetricCell label="Total Credits" value={inr(result.metrics?.total_credits)} highlight={COLORS.green} />
                <MetricCell label="Total Debits" value={inr(result.metrics?.total_debits)} highlight="#ff8888" />
                <MetricCell
                  label="Net Change"
                  value={inr(result.metrics?.net_change)}
                  highlight={(result.metrics?.net_change || 0) >= 0 ? COLORS.green : "#ff8888"}
                />
                <MetricCell label="Avg Monthly Credit" value={inr(result.metrics?.avg_monthly_credit)} />
                <MetricCell label="Avg Monthly Debit" value={inr(result.metrics?.avg_monthly_debit)} />
                <MetricCell label="Largest Single Credit" value={inr(result.metrics?.largest_single_credit)} highlight={COLORS.review} />
              </div>
              <div style={{
                marginTop: 10,
                display: "grid",
                gridTemplateColumns: "repeat(3, 1fr)",
                gap: 10,
              }}>
                <MetricCell label="Opening Balance" value={inr(result.metrics?.opening_balance)} />
                <MetricCell label="Closing Balance" value={inr(result.metrics?.closing_balance)} />
                <MetricCell label="Statement Period" value={`${result.metrics?.period_months?.toFixed(1) ?? "?"} months`} />
              </div>
            </Panel>

            {/* ── Panel 5: Account Tags ── */}
            <Panel title="Account Autotags" accent={verdictColor + "50"}>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 0 }}>
                {result.autotags?.account?.map((tag) => (
                  <TagPill key={tag} tag={tag} />
                ))}
                {(!result.autotags?.account?.length) && (
                  <span style={{ color: COLORS.muted, fontSize: 13 }}>No account-level tags</span>
                )}
              </div>
            </Panel>

            {/* ── Panel 6: Rule Findings ── */}
            <Panel title="Fraud Rules Engine">
              <div>
                {result.findings?.map((f, i) => (
                  <RuleRow key={i} finding={f} />
                ))}
              </div>
            </Panel>

            {/* ── Panel 7: Transaction Table ── */}
            <Panel title={`Transaction Autotags${taggedOnly.length > 0 ? ` · ${taggedOnly.length} flagged` : ""}`}>
              {allTxns.length === 0 ? (
                <div style={{ color: COLORS.muted, fontSize: 13 }}>
                  No transactions could be parsed from this PDF. The file may use an unsupported format.
                </div>
              ) : (
                <>
                  {/* Table */}
                  <div style={{ overflowX: "auto" }}>
                    <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12 }}>
                      <thead>
                        <tr style={{ borderBottom: `1px solid ${COLORS.border}` }}>
                          {["Date", "Description", "Credit", "Debit", "Balance", "Tags"].map((h) => (
                            <th key={h} style={{
                              textAlign: "left",
                              padding: "8px 10px",
                              color: COLORS.muted,
                              fontWeight: 700,
                              fontSize: 10,
                              textTransform: "uppercase",
                              letterSpacing: "0.08em",
                              whiteSpace: "nowrap",
                            }}>{h}</th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {displayedTxns.map((tx, i) => {
                          const hasRed = tx.tags?.some(t => TAG_COLOR(t).color === "#ff6666");
                          const hasYellow = tx.tags?.some(t => TAG_COLOR(t).color === "#ffdd44");
                          const rowBg = hasRed ? "#ff44440a" : hasYellow ? "#ffcc000a" : "transparent";

                          return (
                            <tr key={i} style={{
                              borderBottom: `1px solid ${COLORS.border}`,
                              background: rowBg,
                            }}>
                              <td style={{ padding: "8px 10px", color: COLORS.textDim, whiteSpace: "nowrap", fontFamily: "monospace", fontSize: 11 }}>
                                {tx.date_str || "—"}
                              </td>
                              <td style={{ padding: "8px 10px", color: COLORS.text, maxWidth: 200, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                                {tx.description || "—"}
                              </td>
                              <td style={{ padding: "8px 10px", color: COLORS.green, fontFamily: "monospace", textAlign: "right", whiteSpace: "nowrap" }}>
                                {tx.credit ? inr(tx.credit) : ""}
                              </td>
                              <td style={{ padding: "8px 10px", color: "#ff8888", fontFamily: "monospace", textAlign: "right", whiteSpace: "nowrap" }}>
                                {tx.debit ? inr(tx.debit) : ""}
                              </td>
                              <td style={{ padding: "8px 10px", color: COLORS.textDim, fontFamily: "monospace", textAlign: "right", whiteSpace: "nowrap" }}>
                                {tx.balance != null ? inr(tx.balance) : "—"}
                              </td>
                              <td style={{ padding: "8px 10px" }}>
                                <div style={{ display: "flex", flexWrap: "wrap", gap: 2 }}>
                                  {tx.tags?.map((tag) => <TagPill key={tag} tag={tag} />)}
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>

                  {/* Toggle */}
                  <div style={{ marginTop: 12, display: "flex", gap: 12, alignItems: "center" }}>
                    <button
                      onClick={() => setShowAllTx(!showAllTx)}
                      style={{
                        background: "transparent",
                        border: `1px solid ${COLORS.border}`,
                        color: COLORS.muted,
                        borderRadius: 5,
                        padding: "5px 12px",
                        fontSize: 12,
                        cursor: "pointer",
                      }}
                    >
                      {showAllTx
                        ? `Show flagged only (${taggedOnly.length})`
                        : `Show all transactions (${allTxns.length})`}
                    </button>
                    <span style={{ fontSize: 11, color: COLORS.muted }}>
                      {taggedOnly.length} of {allTxns.length} transactions have tags
                    </span>
                  </div>
                </>
              )}
            </Panel>

            {/* ── Panel 8: Statement Details ── */}
            <Panel title="Statement Details">
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, fontSize: 13 }}>
                {[
                  ["Bank", result.metadata?.bank_name || "Unknown"],
                  ["Account", result.metadata?.account_number || "Not found"],
                  ["Period", result.metadata?.period || "Unknown"],
                  ["Pages", result.metadata?.page_count ?? "—"],
                  ["Transactions", result.metadata?.transaction_count ?? "—"],
                  ["Loan Date", loanDate || "Not provided"],
                ].map(([label, value]) => (
                  <div key={label} style={{ display: "flex", gap: 8 }}>
                    <span style={{ color: COLORS.muted, minWidth: 110 }}>{label}</span>
                    <span style={{ color: COLORS.text, fontFamily: "monospace" }}>{value}</span>
                  </div>
                ))}
              </div>
            </Panel>

            {/* ── Panel 9: TEE Attestation ── */}
            {(() => {
              const tee = result.tee;
              const src = result.explanation_source;
              const isTEE = src === "near_ai_tee";
              const accentColor = tee?.enclave_verified ? "#a78bfa" : COLORS.border;

              return (
                <Panel title="Trusted Execution Environment" accent={accentColor + "80"}>
                  <div style={{ display: "flex", alignItems: "flex-start", gap: 16 }}>
                    {/* Status icon */}
                    <div style={{
                      fontSize: 28,
                      lineHeight: 1,
                      minWidth: 36,
                      marginTop: 2,
                    }}>
                      {tee?.enclave_verified ? "🔒" : "🔓"}
                    </div>

                    <div style={{ flex: 1 }}>
                      {/* Status line */}
                      <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 8 }}>
                        <span style={{
                          fontSize: 13,
                          fontWeight: 700,
                          color: tee?.enclave_verified ? "#c4b5fd" : COLORS.muted,
                        }}>
                          {tee?.enclave_verified
                            ? "Analysis ran inside Intel TDX enclave — NEAR AI Cloud"
                            : isTEE
                            ? "TEE inference succeeded — attestation fetch failed"
                            : src === "claude"
                            ? "Analysis ran via Anthropic Claude (no TEE)"
                            : "No AI provider configured"}
                        </span>
                        <span style={{
                          fontSize: 10,
                          fontWeight: 700,
                          padding: "2px 7px",
                          borderRadius: 3,
                          background: tee?.enclave_verified ? "#a78bfa22" : "#ffffff0d",
                          color: tee?.enclave_verified ? "#c4b5fd" : COLORS.muted,
                          border: `1px solid ${tee?.enclave_verified ? "#a78bfa44" : COLORS.border}`,
                        }}>
                          {tee?.tee_type || "Intel TDX"}
                        </span>
                      </div>

                      {/* Explanation source badge */}
                      <div style={{ marginBottom: 10 }}>
                        <span style={{
                          fontSize: 11,
                          color: COLORS.muted,
                          fontFamily: "monospace",
                        }}>
                          Explanation source:{" "}
                          <span style={{
                            color: isTEE ? "#c4b5fd" : src === "claude" ? COLORS.green : COLORS.muted,
                            fontWeight: 700,
                          }}>
                            {isTEE
                              ? `NEAR AI (${tee?.model_used || "TEE model"})`
                              : src === "claude"
                              ? "Anthropic Claude Sonnet 4"
                              : "none"}
                          </span>
                        </span>
                      </div>

                      {/* Attestation hash — the wow moment */}
                      {tee?.attestation_hash && (
                        <div style={{
                          background: "#a78bfa0d",
                          border: "1px solid #a78bfa30",
                          borderRadius: 6,
                          padding: "12px 14px",
                          marginBottom: 10,
                        }}>
                          <div style={{
                            fontSize: 10,
                            fontWeight: 700,
                            color: "#a78bfa",
                            textTransform: "uppercase",
                            letterSpacing: "0.1em",
                            marginBottom: 6,
                          }}>
                            Attestation Fingerprint (SHA-256)
                          </div>
                          <div style={{
                            fontFamily: "monospace",
                            fontSize: 11,
                            color: "#c4b5fd",
                            wordBreak: "break-all",
                            lineHeight: 1.6,
                          }}>
                            {tee.attestation_hash}
                          </div>
                          <div style={{
                            fontSize: 11,
                            color: COLORS.muted,
                            marginTop: 8,
                            lineHeight: 1.5,
                          }}>
                            This hash proves the inference ran inside a verified Intel TDX enclave.
                            Raw financial data — every transaction, every balance — was never readable
                            by NEAR AI's servers or anyone else.
                          </div>
                        </div>
                      )}

                      {/* Error state */}
                      {tee?.error && !tee?.enclave_verified && (
                        <div style={{
                          fontSize: 12,
                          color: COLORS.muted,
                          fontFamily: "monospace",
                          background: COLORS.surfaceAlt,
                          padding: "8px 10px",
                          borderRadius: 5,
                          border: `1px solid ${COLORS.border}`,
                        }}>
                          {tee.error}
                        </div>
                      )}

                      {/* TEE explanation for non-technical audience */}
                      {!tee?.enclave_verified && src !== "none" && (
                        <div style={{ fontSize: 12, color: COLORS.muted, lineHeight: 1.6 }}>
                          In production: configure <code style={{ color: COLORS.textDim, fontFamily: "monospace" }}>NEAR_AI_API_KEY</code> to
                          route inference through a NEAR AI Cloud TEE — borrower data
                          processed inside an Intel TDX enclave with cryptographic proof.
                        </div>
                      )}
                    </div>
                  </div>
                </Panel>
              );
            })()}
          </>
        )}
      </div>
    </div>
  );
}

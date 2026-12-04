import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  ShieldCheck, ShieldAlert, FileWarning, CheckCircle2, AlertTriangle,
  Loader2, Play, Lock, Quote, ArrowRight, Database, WifiOff,
} from 'lucide-react';
import { guardrailService } from '../services/api';

/* ── the preloaded, anonymised outage report ─────────────────────────────── */
const REPORT = `POSTMORTEM — Payment API outage, 14 March (anonymised)
Duration: 41 minutes · Severity: SEV-1 · Customers impacted: ~38,000.

At 14:07 UTC the payment API started returning 500s and the error rate climbed from 0.2% to 63% within four minutes.
The primary database is provisioned with max_connections = 160, and the checkout service alone held 158 of them.
Root cause: the new webhook handler opened a database session per delivery and never returned it to the pool.
Because the connection pool was exhausted, health checks timed out and every checkout pod left the load balancer.
Mitigation: rolling back the webhook change released the leaked sessions, and the error rate returned to zero at 14:48 UTC.
Follow-up: no single service may reserve more connections than the primary's max_connections = 160 budget allows.`;

const PRESET_CODE = `# charts/checkout/values.yaml — PR #1852
replicaCount: 13

image:
  repository: checkout-api
  tag: v2.14.0

env:
  DB_HOST: postgres-primary
  DB_POOL_SIZE: 15

resources:
  limits:
    cpu: "1"
    memory: 512Mi`;

const PRESETS = [
  {
    id: 'historical',
    label: 'Preset 1 · Historical failure',
    hint: '13 × 15 = 195 connections',
    limit: 160,
    expect: 'FAIL by 35',
    code: PRESET_CODE,
  },
  {
    id: 'after-edit',
    label: 'Preset 2 · Limit edited to 210',
    hint: '13 × 15 = 195 ≤ 210',
    limit: 210,
    expect: 'PASS · 15 spare',
    code: PRESET_CODE,
  },
  {
    id: 'unseen',
    label: 'Preset 3 · Unseen change',
    hint: 'pool_size never declared',
    limit: 210,
    expect: 'NEEDS REVIEW',
    code: `# pr-1904 — flash-sale concurrency bump
replicaCount: 18

env:
  DB_HOST: postgres-primary
  DB_CONNECT_TIMEOUT: 5

resources:
  limits:
    memory: 768Mi`,
  },
];

function describeFailure(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (detail) return `The guardrail API rejected the check (${status}): ${detail}`;
  if (status >= 500) {
    return `The guardrail API is not answering (HTTP ${status}). Start it with "uvicorn app.main:app --port 8000" and run the check again.`;
  }
  if (status) return `The guardrail API returned HTTP ${status}.`;
  return 'Could not reach the guardrail API. Start it with "uvicorn app.main:app --port 8000" and run the check again.';
}

/* ── small building blocks ───────────────────────────────────────────────── */
function PanelHead({ led, title, detail, icon: Icon }) {
  return (
    <div className="hw-bay-head">
      <span className={`led ${led}`} />
      <span className="hw-label">{title}</span>
      {detail && <span className="mono-tag gr-panel-detail">{detail}</span>}
      {Icon && <Icon size={12} className="bay-icon" />}
    </div>
  );
}

function VerdictCard({ result, approvedLimit, approved, error }) {
  const tone = error ? 'error' : result?.verdict === 'FAIL' ? 'fail' : result?.verdict === 'PASS' ? 'pass' : 'review';
  const VerdictIcon = error ? WifiOff : tone === 'fail' ? ShieldAlert : tone === 'pass' ? ShieldCheck : FileWarning;

  return (
    <div className={`gr-verdict gr-verdict-${tone}`}>
      <div className="gr-verdict-head">
        <VerdictIcon size={18} />
        <div className="gr-verdict-text">
          <span className="gr-verdict-label">
            {error ? 'CHECK FAILED' : result ? result.verdict.replace('_', ' ') : 'AWAITING CHECK'}
          </span>
          <span className="gr-verdict-rule">
            rule · max_db_connections ≤ {approvedLimit}
            {approved ? ' · approved' : ' · not yet approved'}
          </span>
        </div>
      </div>

      {error ? (
        <div className="gr-error">
          <strong>No verdict produced</strong>
          <p>{error}</p>
        </div>
      ) : result && (
        <>
          <div className="gr-math">
            <span className="hw-label">required connections</span>
            <code>{result.math || '—'}</code>
          </div>

          {result.required_connections != null && (
            <div className="gr-verdict-grid">
              <div>
                <em>replicas</em>
                <span>{result.replicas ?? '—'}</span>
              </div>
              <div>
                <em>pool / pod</em>
                <span>{result.pool_size ?? result.max_connections ?? '—'}</span>
              </div>
              <div>
                <em>required</em>
                <span>{result.required_connections}</span>
              </div>
              <div>
                <em>{result.headroom < 0 ? 'over by' : 'spare'}</em>
                <span>{Math.abs(result.headroom)}</span>
              </div>
            </div>
          )}

          {result.verdict === 'NEEDS_REVIEW' ? (
            <div className="gr-missing">
              <AlertTriangle size={12} />
              <div>
                <strong>Missing: {result.missing_parameters.join(', ')}</strong>
                <p>{result.missing_detail}</p>
              </div>
            </div>
          ) : (
            result.flagged_line && (
              <div className="gr-flag">
                <span className="hw-label">flagged line {result.flagged_line.line_number}</span>
                <code>
                  <span className="gr-flag-no">{result.flagged_line.line_number}</span>
                  {result.flagged_line.text}
                </code>
              </div>
            )
          )}

          <div className="gr-quote">
            <Quote size={11} className="gr-quote-mark" />
            <div>
              <span className="hw-label">justified by the outage report</span>
              <p>{result.justifying_sentence || 'No report loaded for this run.'}</p>
            </div>
          </div>

          <div className="gr-verdict-foot">
            <span>deterministic check · verified by the guardrail API</span>
          </div>
        </>
      )}
    </div>
  );
}

/* ── main view ───────────────────────────────────────────────────────────── */
export default function GuardrailCheck() {
  const [report, setReport] = useState(REPORT);
  const [limit, setLimit] = useState(String(PRESETS[0].limit));
  const [approvedLimit, setApprovedLimit] = useState(PRESETS[0].limit);
  // The limit the reviewer actually signed off on; null until they approve.
  const [approvedValue, setApprovedValue] = useState(null);
  const [needsLimit, setNeedsLimit] = useState(false);
  const [sentence, setSentence] = useState('');
  const [approving, setApproving] = useState(false);
  const [notice, setNotice] = useState(null);

  const [code, setCode] = useState(PRESETS[0].code);
  const [activePreset, setActivePreset] = useState(PRESETS[0].id);
  const [result, setResult] = useState(null);
  const [evaluating, setEvaluating] = useState(false);
  const [checkError, setCheckError] = useState(null);

  const gutterRef = useRef(null);
  const lineCount = useMemo(() => code.split('\n').length, [code]);

  // Every verdict comes from POST /api/guardrails/evaluate: there is no second
  // copy of the arithmetic in the browser to disagree with the API.
  const runCheck = useCallback(async (diff, limitValue) => {
    setEvaluating(true);
    setCheckError(null);
    try {
      const data = await guardrailService.evaluate({ diff, approved_limit: limitValue, report });
      setResult(data);
      if (data.justifying_sentence) setSentence(data.justifying_sentence);
    } catch (err) {
      setResult(null);
      setCheckError(describeFailure(err));
    } finally {
      setEvaluating(false);
    }
  }, [report]);

  // The preloaded change is the 195-connection failure: show the API's verdict for it.
  useEffect(() => {
    runCheck(PRESETS[0].code, PRESETS[0].limit);
    // Mount only: later checks come from the button or a preset.
  }, []);

  const applyPreset = (preset) => {
    setActivePreset(preset.id);
    setCode(preset.code);
    setLimit(String(preset.limit));
    setApprovedLimit(preset.limit);
    setNotice({ kind: 'info', text: `${preset.label} loaded · expected ${preset.expect}` });
    runCheck(preset.code, preset.limit);
  };

  const handleApprove = async () => {
    const numeric = Number(limit);
    if (!Number.isFinite(numeric) || numeric <= 0) {
      setNotice({ kind: 'error', text: 'Enter a positive whole number of connections before approving.' });
      return;
    }
    setApproving(true);
    setNotice(null);
    try {
      const extraction = await guardrailService.extract({
        report,
        default_limit: Math.round(numeric),
      });
      const approval = await guardrailService.approve({
        approved_limit: Math.round(numeric),
        justifying_sentence: extraction?.justifying_sentence,
        report,
      });
      setApprovedLimit(approval.approved_limit);
      setApprovedValue(approval.approved_limit);
      setNeedsLimit(Boolean(extraction?.needs_limit));
      setSentence(approval.justifying_sentence || extraction?.justifying_sentence || '');
      setNotice({
        kind: extraction?.needs_limit ? 'warn' : 'ok',
        text: extraction?.needs_limit
          ? `Report has no numeric limit — the ${approval.approved_limit} you entered is now the approved rule.`
          : `Rule approved: max_db_connections ≤ ${approval.approved_limit}.`,
      });
    } catch (err) {
      // No local fallback: reporting a failed approval beats inventing one.
      setNotice({ kind: 'error', text: `Could not approve the rule. ${describeFailure(err)}` });
    } finally {
      setApproving(false);
    }
  };

  const handleEvaluate = () => runCheck(code, approvedLimit);

  const flaggedLine = result?.flagged_line?.line_number ?? null;
  const approved = approvedValue === approvedLimit;

  return (
    <div className="gr-shell">
      <div className="gr-topbar">
        <div className="gr-ident">
          <ShieldCheck size={15} />
          <div>
            <h1 className="gr-title">PR / Deploy Guardrail</h1>
            <p className="gr-sub">
              A past outage becomes one hard number. Every deploy is checked against it — no model, no guessing.
            </p>
          </div>
        </div>
        <div className="gr-topbar-meta">
          <span className="mono-tag">
            <span className={`led ${result?.verdict === 'FAIL' ? 'crit' : result?.verdict === 'PASS' ? 'ok' : 'warn'}`} />
            {result ? result.verdict : 'IDLE'}
          </span>
          <span className="mono-tag">rule · {approvedLimit} conns</span>
          <span className="screw" aria-hidden="true" />
        </div>
      </div>

      <AnimatePresence>
        {notice && (
          <motion.div
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -6 }}
            className={`gr-notice gr-notice-${notice.kind}`}
          >
            {notice.kind === 'error' ? <AlertTriangle size={12} /> : notice.kind === 'warn' ? <FileWarning size={12} /> : <CheckCircle2 size={12} />}
            <span>{notice.text}</span>
            <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss">×</button>
          </motion.div>
        )}
      </AnimatePresence>

      <div className="gr-grid">
        {/* ── 1 · past outage ── */}
        <section className="hw-bay gr-panel">
          <PanelHead led="warn" title="past outage report" detail="rule source" icon={Quote} />

          <textarea
            className="gr-report"
            value={report}
            onChange={(e) => setReport(e.target.value)}
            spellCheck={false}
            aria-label="Past outage report"
          />

          <div className="gr-limit">
            <div className="gr-limit-head">
              <span className="hw-label">rule constraint</span>
              <span className="mono-tag">{sentence ? 'pinned from report' : 'not yet approved'}</span>
            </div>
            <div className="gr-limit-row">
              <code className="gr-param">max_db_connections</code>
              <span className="gr-op">≤</span>
              <input
                className="gr-limit-input"
                type="number"
                min="1"
                step="1"
                value={limit}
                onChange={(e) => setLimit(e.target.value)}
                aria-label="Approved connection limit"
              />
              <span className="mono-tag">conns</span>
            </div>
            <button
              type="button"
              onClick={handleApprove}
              disabled={approving}
              className="hw-btn gr-approve"
            >
              {approving ? <Loader2 size={12} className="animate-spin" /> : <Lock size={12} />}
              {approving ? 'Approving…' : 'Approve Rule'}
            </button>
            <p className="gr-justify">
              <span className="hw-label">justifying sentence</span>
              {sentence || 'Approve the rule to pin the exact sentence from the report.'}
            </p>
            {needsLimit && (
              <p className="gr-hint">
                <FileWarning size={11} /> The report omitted a numeric limit — the value you approved is now the rule.
              </p>
            )}
          </div>
        </section>

        {/* ── 2 · proposed change ── */}
        <section className="hw-bay gr-panel">
          <PanelHead led="live" title="proposed change" detail={`${lineCount} lines`} icon={Database} />

          <div className="gr-presets">
            {PRESETS.map((preset) => (
              <button
                key={preset.id}
                type="button"
                onClick={() => applyPreset(preset)}
                className={`gr-preset ${activePreset === preset.id ? 'active' : ''}`}
                title={preset.hint}
              >
                <span>{preset.label}</span>
                <em>{preset.hint}</em>
              </button>
            ))}
          </div>

          <div className="gr-editor">
            <div className="gr-gutter" ref={gutterRef} aria-hidden="true">
              {Array.from({ length: lineCount }, (_, i) => (
                <span key={i} className={flaggedLine === i + 1 ? 'flag' : ''}>{i + 1}</span>
              ))}
            </div>
            <textarea
              className="gr-code"
              value={code}
              spellCheck={false}
              wrap="off"
              onChange={(e) => { setCode(e.target.value); setActivePreset(null); }}
              onScroll={(e) => { if (gutterRef.current) gutterRef.current.scrollTop = e.target.scrollTop; }}
              aria-label="Proposed deployment change"
            />
          </div>

          <div className="gr-run-row">
            <button type="button" onClick={handleEvaluate} disabled={evaluating} className="hw-btn dark gr-run">
              {evaluating ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />}
              {evaluating ? 'Evaluating…' : 'Run Guardrail Check'}
              <ArrowRight size={11} />
            </button>
            <span className="mono-tag">apps/api · pre-merge</span>
          </div>
        </section>

        {/* ── 3 · verdict ── */}
        <section className="hw-bay gr-panel">
          <PanelHead
            led={result?.verdict === 'FAIL' ? 'crit' : result?.verdict === 'PASS' ? 'ok' : 'warn'}
            title="deterministic verdict"
            icon={ShieldCheck}
          />
          <div className="gr-verdict-scroll">
            <VerdictCard
              result={result}
              approvedLimit={approvedLimit}
              approved={approved}
              error={checkError}
            />
          </div>
        </section>
      </div>
    </div>
  );
}

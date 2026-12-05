import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ShieldCheck, ShieldAlert, FileWarning, Loader2, Play, Lock, Quote, WifiOff,
  ClipboardCopy, FileCode2, ExternalLink, RotateCcw, Wand2, ChevronDown,
  ChevronRight, Clock, Github,
} from 'lucide-react';
import { guardrailService, incidentService } from '../services/api';

const DEMO_INCIDENT_ID = 'INC-2026-03-14-CHECKOUT-POOL';
const RULE_ID = 'checkout-db-pool-budget';
const SERVICE = 'checkout-api';
const ENVIRONMENT = 'prod';

/* ── demonstration data (checked into demo/checkout-api) ─────────────────── */

const BASE = `apiVersion: apps/v1
kind: Deployment
metadata:
  name: checkout-api
  namespace: prod
spec:
  replicas: 2
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 25%
      maxUnavailable: 0
  template:
    spec:
      containers:
        - name: checkout-api
          image: registry.example.com/checkout-api:v2.13.2
          env:
            - name: DB_HOST
              value: "postgres-primary"
            - name: DB_POOL_SIZE
              value: "10"`;

const UNSAFE = `apiVersion: apps/v1
kind: Deployment
metadata:
  name: checkout-api
  namespace: prod
spec:
  replicas: 13
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 4
  template:
    spec:
      containers:
        - name: checkout-api
          image: registry.example.com/checkout-api:v2.14.0
          env:
            - name: DB_HOST
              value: "postgres-primary"
            - name: DB_POOL_SIZE
              value: "15"`;

const CORRECTED = UNSAFE.replace('value: "15"', 'value: "9"')
  .replace('v2.14.0', 'v2.14.1');

const MISSING_EVIDENCE = `apiVersion: apps/v1
kind: Deployment
metadata:
  name: checkout-api
  namespace: prod
spec:
  replicas: 13
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 4
  template:
    spec:
      containers:
        - name: checkout-api
          image: registry.example.com/checkout-api:v2.14.0
          env:
            - name: DB_HOST
              value: "postgres-primary"
            - name: DB_POOL_SIZE
              valueFrom:
                configMapKeyRef:
                  name: checkout-config
                  key: db_pool_size`;

const DEMO_CASES = [
  {
    id: 'unsafe',
    label: 'Unsafe rollout',
    description: '13 replicas + 4 surge pods, pool 15',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: UNSAFE,
    base: BASE,
  },
  {
    id: 'corrected',
    label: 'Corrected rollout',
    description: 'Same rollout, pool 9',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: CORRECTED,
    base: BASE,
  },
  {
    id: 'missing',
    label: 'Missing evidence',
    description: 'Pool comes from a ConfigMap, so the check cannot resolve it',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: MISSING_EVIDENCE,
    base: BASE,
  },
];

const CHECK_STATES = {
  required: {
    label: 'Check required',
    icon: Clock,
    explain: 'This configuration has not been evaluated against the adopted rule yet.',
  },
  checking: {
    label: 'Checking',
    icon: Loader2,
    explain: 'Comparing the proposed configuration with the adopted rule.',
  },
  passed: {
    label: 'Passed',
    icon: ShieldCheck,
    explain: 'The proposed capacity fits the allocation reserved for this service.',
  },
  blocked: {
    label: 'Blocked',
    icon: ShieldAlert,
    explain: 'The proposed capacity exceeds the allocation reserved for this service.',
  },
  review: {
    label: 'Review required',
    icon: FileWarning,
    explain: 'The check cannot reach a verdict until the listed input or review is resolved.',
  },
  unavailable: {
    label: 'Check unavailable',
    icon: WifiOff,
    explain: 'The guardrail API could not be reached, so no verdict exists for this revision.',
  },
};

/* ── helpers ─────────────────────────────────────────────────────────────── */

function diffLines(base, head) {
  const a = (base || '').split('\n');
  const b = (head || '').split('\n');
  const rows = [];
  const dp = Array.from({ length: a.length + 1 }, () => new Uint16Array(b.length + 1));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  let i = 0;
  let j = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      rows.push({ type: 'same', text: a[i], baseNo: i + 1, headNo: j + 1 });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      rows.push({ type: 'del', text: a[i], baseNo: i + 1 });
      i += 1;
    } else {
      rows.push({ type: 'add', text: b[j], headNo: j + 1 });
      j += 1;
    }
  }
  while (i < a.length) { rows.push({ type: 'del', text: a[i], baseNo: i + 1 }); i += 1; }
  while (j < b.length) { rows.push({ type: 'add', text: b[j], headNo: j + 1 }); j += 1; }
  return rows;
}

function describeFailure(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (detail) return `The guardrail API rejected the request (${status}): ${detail}`;
  if (status >= 500) return `The guardrail API is not answering (HTTP ${status}).`;
  if (status) return `The guardrail API returned HTTP ${status}.`;
  return 'Could not reach the guardrail API.';
}

function revisionKey({ path, content, baseContent, rule }) {
  return JSON.stringify([path, content, baseContent, rule?.rule_id, rule?.version]);
}

function formatDate(value) {
  if (!value) return 'date unknown';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? 'date unknown' : date.toLocaleDateString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric',
  });
}

function suggestFix(content, calculation) {
  if (!calculation?.suggestion) return null;
  const value = String(calculation.suggestion.pool_size);
  const envVar = calculation.pool_env_var || 'DB_POOL_SIZE';
  const pattern = new RegExp(`(name:\\s*${envVar}\\s*\\n\\s*value:\\s*")[^"]*(")`);
  if (!pattern.test(content)) return null;
  const next = content.replace(pattern, `$1${value}$2`);

  const lines = next.split('\n');
  const nameIndex = lines.findIndex((line) => new RegExp(`name:\\s*${envVar}\\b`).test(line));
  let lineNumber = null;
  if (nameIndex >= 0) {
    for (let index = nameIndex; index < Math.min(nameIndex + 4, lines.length); index += 1) {
      if (/^\s*value:/.test(lines[index])) { lineNumber = index + 1; break; }
    }
  }
  return { content: next, value, lineNumber };
}

/* ── shared pieces ───────────────────────────────────────────────────────── */

function Field({ label, children, htmlFor }) {
  return (
    <label className="dc-field" htmlFor={htmlFor}>
      <span className="dc-field-label">{label}</span>
      {children}
    </label>
  );
}

function StatePill({ state, compact = false }) {
  const config = CHECK_STATES[state];
  const Icon = config.icon;
  return (
    <span className={`dc-state dc-state-${state}`} title={config.explain}>
      <Icon size={13} className={state === 'checking' ? 'animate-spin' : undefined} />
      {!compact && config.label}
    </span>
  );
}

function VerdictPanel({
  state, result, error, rule, revision, stale, onRetry, onPreviewFix, preview,
  onApplyPreview, onDiscardPreview, onCheck, checking,
}) {
  const config = CHECK_STATES[state];
  const Icon = config.icon;
  const calc = result?.calculation;
  const suggestion = calc?.suggestion;

  return (
    <div className={`dc-result dc-result-${state}`}>
      <div className="dc-result-head">
        <span className="dc-result-icon"><Icon size={18} className={state === 'checking' ? 'animate-spin' : undefined} /></span>
        <div>
          <h3 className="dc-result-title">{config.label}</h3>
          <p className="dc-result-explain">{config.explain}</p>
        </div>
      </div>

      {state === 'unavailable' && (
        <div className="dc-inline-error" role="alert">
          <p>{error}</p>
          <button type="button" className="hw-btn" onClick={onRetry}>Retry check</button>
        </div>
      )}

      {state === 'required' && (
        <>
          <p className="dc-muted">
            {stale
              ? 'The configuration changed after the last evaluation, so the previous result was discarded.'
              : 'Run the check to evaluate this revision against the adopted rule.'}
          </p>
          <button type="button" className="hw-btn dark dc-wide" onClick={onCheck} disabled={checking || !rule}>
            {checking ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
            Check proposed change
          </button>
        </>
      )}

      {state === 'review' && !result && (
        <div className="dc-checks">
          <p><strong>No adopted rule</strong> for this service yet. A draft must be created from incident evidence, reviewed and adopted before a verdict exists.</p>
        </div>
      )}

      {state === 'review' && result && (
        <div className="dc-checks">
          {(result.checks || []).map((check) => (
            <p key={check.code}><strong>{check.code}</strong> {check.message}</p>
          ))}
          {result.message && <p className="dc-muted">{result.message}</p>}
        </div>
      )}

      {result && (state === 'passed' || state === 'blocked') && (
        <>
          <div className="dc-calc">
            <span className="dc-calc-label">Required capacity</span>
            <code>{calc.math}</code>
          </div>
          <dl className="dc-facts">
            <div><dt>Allocation</dt><dd>{calc.allocation}</dd></div>
            <div><dt>Peak pods</dt><dd>{calc.planned_pods}</dd></div>
            <div><dt>Pool per pod</dt><dd>{calc.connections_per_pod}</dd></div>
            <div>
              <dt>{calc.headroom < 0 ? 'Exceeded by' : 'Remaining'}</dt>
              <dd className={calc.headroom < 0 ? 'dc-bad' : 'dc-good'}>{Math.abs(calc.headroom)}</dd>
            </div>
          </dl>
          <p className="dc-line">
            <span>Surge</span> {calc.surge_reason}
          </p>
          {result.flagged && (
            <div className="dc-offender">
              <span className="dc-offender-label">Offending setting · line {result.flagged.line_number}</span>
              <code>{result.flagged.text}</code>
            </div>
          )}
        </>
      )}

      {state === 'blocked' && suggestion && !preview && (
        <div className="dc-suggestion">
          <span className="dc-suggestion-label">Fits this allocation</span>
          <code>{suggestion.setting}</code>
          <p>{suggestion.math}</p>
          <p className="dc-muted">{suggestion.explanation}</p>
          <button type="button" className="hw-btn" onClick={onPreviewFix}>
            <Wand2 size={12} /> Preview suggested fix
          </button>
        </div>
      )}

      {preview && (
        <div className="dc-preview">
          <span className="dc-preview-label">Previewing correction</span>
          <p>
            Line {preview.lineNumber || '—'}: <code>DB_POOL_SIZE = {preview.value}</code> — evaluated by the same rule.
          </p>
          <div className="dc-preview-actions">
            <button type="button" className="hw-btn dark" onClick={onApplyPreview}>Keep correction</button>
            <button type="button" className="hw-btn" onClick={onDiscardPreview}>Discard</button>
          </div>
        </div>
      )}

      {result?.assumptions?.length > 0 && (
        <details className="dc-assumptions">
          <summary>Assumptions behind this verdict ({result.assumptions.length})</summary>
          <ul>{result.assumptions.map((item) => <li key={item}>{item}</li>)}</ul>
        </details>
      )}

      {result?.evidence?.quote && (
        <div className="dc-quote">
          <Quote size={12} />
          <div>
            <span className="dc-quote-label">Evidence · incident {result.evidence.incident_id}</span>
            <p>{result.evidence.quote}</p>
          </div>
        </div>
      )}

      {result?.local_command && (
        <div className="dc-cmd">
          <span className="dc-quote-label">Verify locally</span>
          <code>{result.local_command}</code>
          <button
            type="button"
            className="dc-copy"
            onClick={() => navigator.clipboard?.writeText(result.local_command)}
            aria-label="Copy local verification command"
          >
            <ClipboardCopy size={13} />
          </button>
        </div>
      )}

      {(state === 'passed' || state === 'blocked') && (
        <p className="dc-revision">
          Input {revision || result?.file?.revision} · rule {rule?.rule_id} v{rule?.version}
        </p>
      )}
    </div>
  );
}

/* ── main view ───────────────────────────────────────────────────────────── */

export default function GuardrailCheck({ focusIncidentId, onClearFocus, onOpenIncidents, isVisible = true }) {
  const [rules, setRules] = useState([]);
  const [activeRule, setActiveRule] = useState(null);
  const [integration, setIntegration] = useState(null);

  const [incidents, setIncidents] = useState([]);
  const [sourceIncidentId, setSourceIncidentId] = useState(DEMO_INCIDENT_ID);
  const [incident, setIncident] = useState(null);
  const [incidentError, setIncidentError] = useState(null);
  const [showReport, setShowReport] = useState(false);

  const [draft, setDraft] = useState(null);
  const [draftMeta, setDraftMeta] = useState(null);
  const [draftIssues, setDraftIssues] = useState([]);
  const [adoptedSignature, setAdoptedSignature] = useState(null);
  const [busy, setBusy] = useState(null);

  const [allocation, setAllocation] = useState('160');
  const [allocationSource, setAllocationSource] = useState(
    '160 of postgres-primary max_connections reserved for checkout (capacity review 2026-03-10)',
  );
  const [reviewer, setReviewer] = useState('@oncall-lead');

  const [caseId, setCaseId] = useState('unsafe');
  const [path, setPath] = useState(DEMO_CASES[0].path);
  const [code, setCode] = useState(DEMO_CASES[0].content);
  const [baseContent, setBaseContent] = useState(DEMO_CASES[0].base);
  const [tab, setTab] = useState('proposed');
  const [preview, setPreview] = useState(null);

  const [result, setResult] = useState(null);
  const [resultKey, setResultKey] = useState(null);
  const [evaluating, setEvaluating] = useState(false);
  const [apiError, setApiError] = useState(null);
  const [notice, setNotice] = useState(null);

  const wasVisible = useRef(isVisible);
  const seqRef = useRef(0);
  const gutterRef = useRef(null);

  const signature = JSON.stringify({
    sourceIncidentId, allocation, allocationSource, reviewer,
  });
  const reviewInvalidated = Boolean(adoptedSignature) && adoptedSignature !== signature;

  const currentKey = revisionKey({ path, content: code, baseContent, rule: activeRule });
  const stale = Boolean(result) && resultKey !== currentKey;
  const diffRows = useMemo(() => diffLines(baseContent, code), [baseContent, code]);
  const lineCount = code.split('\n').length;
  const flaggedLine = stale ? null : result?.flagged?.line_number ?? null;

  const checkState = (() => {
    if (apiError) return 'unavailable';
    if (evaluating) return 'checking';
    if (!activeRule) return 'review';
    if (!result || stale) return 'required';
    if (result.verdict === 'PASS') return 'passed';
    if (result.verdict === 'FAIL') return 'blocked';
    return 'review';
  })();

  const ruleIncident = draft?.incident || activeRule?.incident || null;
  const evidence = draft?.evidence || activeRule?.evidence || null;

  const runCheck = useCallback(async ({ nextPath, nextCode, nextBase, rule }) => {
    if (!rule) return;
    const seq = ++seqRef.current;
    const key = revisionKey({ path: nextPath, content: nextCode, baseContent: nextBase, rule });
    setEvaluating(true);
    setApiError(null);
    try {
      const data = await guardrailService.evaluate({
        rule_id: rule.rule_id,
        version: rule.version,
        path: nextPath,
        content: nextCode,
        base_path: nextPath,
        base_content: nextBase,
      });
      if (seq !== seqRef.current) return;
      setResult(data);
      setResultKey(key);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setResult(null);
      setResultKey(null);
      setApiError(describeFailure(err));
    } finally {
      if (seq === seqRef.current) setEvaluating(false);
    }
  }, []);

  const refreshRules = useCallback(async () => {
    const listing = await guardrailService.rules();
    const list = listing.rules || [];
    setRules(list);
    return list;
  }, []);

  const loadIncident = useCallback(async (id) => {
    if (!id) return;
    setIncidentError(null);
    try {
      const data = await guardrailService.incident(id);
      setIncident(data);
    } catch (err) {
      setIncident(null);
      setIncidentError(describeFailure(err));
    }
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const listing = await guardrailService.rules();
        if (!alive) return;
        setRules(listing.rules || []);
        const adopted = (listing.rules || [])
          .filter((item) => item.rule_id === RULE_ID && item.status === 'active' && item.review?.status === 'reviewed')
          .sort((a, b) => b.version - a.version)[0];
        if (adopted) {
          setActiveRule(adopted);
          runCheck({ nextPath: DEMO_CASES[0].path, nextCode: DEMO_CASES[0].content, nextBase: DEMO_CASES[0].base, rule: adopted });
        } else {
          setNotice({
            kind: 'warn',
            text: 'No adopted rule for this service yet. Create a draft from the incident evidence and adopt it.',
          });
        }
        // A draft saved before the refresh stays reviewable: adoption must not
        // depend on the tab that happened to create it.
        const pending = (listing.rules || [])
          .filter((item) => item.source === 'drafts' && item.rule_id === RULE_ID)
          .sort((a, b) => b.version - a.version)[0];
        if (pending) {
          try {
            const stored = await guardrailService.rule(RULE_ID, pending.version, 'drafts');
            if (alive) {
              setDraft(stored.rule);
              setReviewer('');
              setAllocation(String(stored.rule.allocation?.connections ?? ''));
              setAllocationSource(stored.rule.allocation?.connections ? stored.rule.allocation.source : '');
              setDraftIssues(pending.problems || []);
            }
          } catch {
            /* an unreadable draft is reported by the rules listing instead */
          }
        }
      } catch (err) {
        if (alive) setApiError(describeFailure(err));
      }
      try {
        const listing = await guardrailService.integration();
        if (alive) setIntegration(listing);
      } catch {
        if (alive) setIntegration({ status: 'unavailable', message: 'Integration status could not be read.' });
      }
      try {
        const list = await incidentService.list();
        if (alive) setIncidents(Array.isArray(list) ? list : []);
      } catch {
        /* the demonstration incident is enough without a configured incident store */
      }
    })();
    return () => { alive = false; };
  }, [runCheck]);

  // This view stays mounted to retain edits; reload newly saved drafts on return.
  useEffect(() => {
    const opening = isVisible && !wasVisible.current;
    wasVisible.current = isVisible;
    if (!opening) return;
    let alive = true;
    (async () => {
      try {
        const listing = await guardrailService.rules();
        if (!alive) return;
        setRules(listing.rules || []);
        const pending = (listing.rules || [])
          .filter(item => item.source === 'drafts' && item.rule_id === RULE_ID)
          .sort((a, b) => b.version - a.version)[0];
        if (pending && (pending.version !== draft?.version || pending.rule_id !== draft?.rule_id)) {
          const stored = await guardrailService.rule(RULE_ID, pending.version, 'drafts');
          if (!alive) return;
          setDraft(stored.rule);
          setDraftMeta(null);
          setDraftIssues(stored.issues || []);
          setAllocation(String(stored.rule.allocation?.connections ?? ''));
          setAllocationSource(stored.rule.allocation?.connections ? stored.rule.allocation.source : '');
          setReviewer('');
          setNotice({ kind: 'info', text: `Loaded draft from ${stored.rule.incident?.title || 'recorded evidence'}. Verify the allocation and source before adopting it.` });
        }
      } catch (err) {
        if (alive) setNotice({ kind: 'error', text: `Could not load the saved draft. ${describeFailure(err)}` });
      }
    })();
    return () => { alive = false; };
  }, [isVisible]);

  useEffect(() => { loadIncident(sourceIncidentId); }, [sourceIncidentId, loadIncident]);

  useEffect(() => {
    if (!focusIncidentId) return;
    setSourceIncidentId(focusIncidentId);
    setDraft(null);
    onClearFocus?.();
  }, [focusIncidentId, onClearFocus]);

  const applyCase = (next) => {
    setCaseId(next.id);
    setPath(next.path);
    setCode(next.content);
    setBaseContent(next.base);
    setPreview(null);
    setTab('proposed');
    runCheck({ nextPath: next.path, nextCode: next.content, nextBase: next.base, rule: activeRule });
  };

  const resetDemo = () => {
    applyCase(DEMO_CASES[0]);
    setSourceIncidentId(DEMO_INCIDENT_ID);
    setShowReport(false);
    setDraft(null);
    setDraftIssues([]);
    setNotice({ kind: 'info', text: 'Demonstration restored to its original state.' });
  };

  const handleCreateDraft = async () => {
    setBusy('draft');
    setNotice(null);
    try {
      const data = await guardrailService.saveDraft({
        incident_id: sourceIncidentId,
        allocation: Number(allocation) > 0 ? Number(allocation) : null,
        allocation_source: allocationSource,
        namespace: ENVIRONMENT,
        deployment: SERVICE,
        container: SERVICE,
        rule_id: RULE_ID,
      });
      setDraft(data.rule);
      setDraftMeta(data);
      setDraftIssues(data.issues || []);
      await refreshRules();
      setNotice({
        kind: data.ready_for_review ? 'ok' : 'warn',
        text: !data.ready_for_review
          ? 'Draft saved, but it is not ready for review. Resolve the listed problems.'
          : data.reused
            ? `Draft ${data.filename} is already awaiting review. Adopt it, or change the evidence or allocation to start a new version.`
            : `Draft ${data.filename} saved for review. It is not enforced until it is adopted and merged.`,
      });
    } catch (err) {
      setNotice({ kind: 'error', text: `Could not create the draft. ${describeFailure(err)}` });
    } finally {
      setBusy(null);
    }
  };

  const handleAdopt = async () => {
    if (!draft) return;
    setBusy('adopt');
    setNotice(null);
    try {
      const data = await guardrailService.adopt({
        rule: {
          ...draft,
          allocation: { ...draft.allocation, connections: Number(allocation), source: allocationSource.trim() },
        },
        reviewed_by: [reviewer],
        pull_request: 'local review',
      });
      const list = await refreshRules();
      const saved = list.find(
        (item) => item.rule_id === data.rule.rule_id && item.version === data.rule.version && item.source === 'rules',
      ) || {
        rule_id: data.rule.rule_id,
        version: data.rule.version,
        status: data.rule.status,
        review: data.rule.review,
        allocation: data.rule.allocation.connections,
        target: data.rule.target,
        incident: data.rule.incident,
        evidence: data.rule.evidence,
        assumptions: data.rule.assumptions,
      };
      setActiveRule(saved);
      setAdoptedSignature(signature);
      setDraft(null);
      setDraftIssues([]);
      setPreview(null);
      setNotice({
        kind: 'ok',
        text: `Adopted ${saved.rule_id} v${saved.version}. ${data.commit_command}`,
      });
      runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: saved });
    } catch (err) {
      setNotice({ kind: 'error', text: `Could not adopt the rule. ${describeFailure(err)}` });
    } finally {
      setBusy(null);
    }
  };

  const handlePreviewFix = () => {
    const fix = suggestFix(code, result?.calculation);
    if (!fix) {
      setNotice({ kind: 'warn', text: 'The suggested fix could not be located in this file; edit the pool setting manually.' });
      return;
    }
    setPreview({ before: code, after: fix.content, value: fix.value, lineNumber: fix.lineNumber });
    setCode(fix.content);
    runCheck({ nextPath: path, nextCode: fix.content, nextBase: baseContent, rule: activeRule });
  };

  const handleDiscardPreview = () => {
    if (!preview) return;
    const restored = preview.before;
    setPreview(null);
    setCode(restored);
    setTab('proposed');
    runCheck({ nextPath: path, nextCode: restored, nextBase: baseContent, rule: activeRule });
  };

  const integrationLabel = (() => {
    if (!integration) return 'GitHub · checking…';
    if (integration.status === 'connected' && integration.check) {
      const state = integration.check.conclusion || integration.check.state || 'unknown';
      return `GitHub · ${state}`;
    }
    if (integration.status === 'pending') return 'GitHub · no run yet';
    if (integration.status === 'unconfigured') return 'GitHub · not connected';
    return 'GitHub · unavailable';
  })();

  const integrationTone = integration?.status === 'connected'
    ? (integration.check?.conclusion === 'success' ? 'ok' : integration.check?.conclusion ? 'crit' : 'warn')
    : 'warn';

  return (
    <div className="dc-shell">
      <header className="dc-header">
        <div className="dc-header-ident">
          <h1>Deploy check</h1>
          <p>Proposed Kubernetes change checked against the connection allocation reserved for this service.</p>
        </div>
        <div className="dc-header-actions">
          <div className="dc-meta" aria-label="Check context">
            <span><em>Service</em> {SERVICE}</span>
            <span><em>Environment</em> {ENVIRONMENT}</span>
            <span><em>Rule</em> {activeRule ? `v${activeRule.version}` : 'none'}</span>
            <span><em>Revision</em> {result?.file?.revision || '—'}</span>
          </div>
          <button
            type="button"
            className="hw-btn dark dc-primary"
            onClick={() => runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: activeRule })}
            disabled={evaluating || !activeRule}
          >
            {evaluating ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}
            Check proposed change
          </button>
        </div>
      </header>

      <div className="dc-statusbar">
        <StatePill state={checkState} />
        {stale && <span className="dc-status-note">Inputs changed since the last check</span>}
        <span className={`dc-integration dc-integration-${integrationTone}`}>
          <Github size={12} /> {integrationLabel}
        </span>
        {integration?.message && integration.status !== 'connected' && (
          <span className="dc-integration-note">{integration.message}</span>
        )}
        {integration?.check?.html_url && (
          <a className="dc-integration-link" href={integration.check.html_url} target="_blank" rel="noreferrer">
            Open check <ExternalLink size={11} />
          </a>
        )}
        <span className="dc-demo-tag">Demo configuration</span>
      </div>

      {notice && (
        <div className={`dc-notice dc-notice-${notice.kind}`} role="status">
          <span>{notice.text}</span>
          <button type="button" onClick={() => setNotice(null)} aria-label="Dismiss">×</button>
        </div>
      )}

      <div className="dc-grid">
        {/* ── left: incident evidence + rule ── */}
        <section className="dc-panel" aria-labelledby="dc-evidence-title">
          <div className="dc-panel-head">
            <h2 id="dc-evidence-title">Incident evidence</h2>
            <span className="dc-panel-tag">Rule source</span>
          </div>

          <div className="dc-incident">
            <h3>{ruleIncident?.title || incident?.title || 'No incident selected'}</h3>
            <p className="dc-muted">
              {formatDate(ruleIncident?.resolved_at || incident?.resolved_at)} · {SERVICE} · {ENVIRONMENT}
              {ruleIncident?.note ? ' · demo data' : ''}
            </p>
          </div>

          {evidence?.quote ? (
            <blockquote className="dc-evidence">
              <p>{evidence.quote}</p>
              <footer>{evidence.reference}</footer>
            </blockquote>
          ) : (
            <p className="dc-inline-error" role="alert">
              This rule has no recorded evidence, so it cannot be trusted as a constraint.
            </p>
          )}

          {activeRule && !draft && sourceIncidentId !== activeRule.incident?.id && (
            <p className="dc-muted dc-small">
              The evidence above belongs to the adopted rule. Creating a draft records the selected incident
              {incident?.title ? ` (${incident.title})` : ''} as its source instead.
            </p>
          )}

          {incidentError && <p className="dc-inline-error">{incidentError}</p>}

          <div className="dc-rulebox">
            <dl className="dc-facts dc-facts-rule">
              <div><dt>Allocation</dt><dd>{activeRule?.allocation ?? '—'} conns</dd></div>
              <div><dt>Rule</dt><dd>{activeRule ? `${activeRule.rule_id} v${activeRule.version}` : 'none adopted'}</dd></div>
              <div><dt>Review</dt><dd>{activeRule?.review?.status || '—'}</dd></div>
              <div><dt>Source</dt><dd>{activeRule?.source_path?.split(/[\\/]/).pop() || '—'}</dd></div>
            </dl>
            {activeRule?.allocation_source && <p className="dc-muted dc-small">{activeRule.allocation_source}</p>}
            <div className="dc-links">
              <button
                type="button"
                className="dc-link"
                onClick={() => setShowReport((value) => !value)}
                aria-expanded={showReport}
              >
                {showReport ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                {showReport ? 'Hide incident' : 'Read incident'}
              </button>
              <button type="button" className="dc-link" onClick={() => onOpenIncidents?.()}>
                <ExternalLink size={12} /> Open in Incidents
              </button>
            </div>
          </div>

          {showReport && (
            <div className="dc-report">
              {incident?.events?.length ? (
                <ol>
                  {incident.events.map((event) => (
                    <li key={event.id}>
                      <span className="dc-report-meta">{event.type} · {event.actor}</span>
                      <p>{event.content}</p>
                    </li>
                  ))}
                </ol>
              ) : (
                <p className="dc-muted">The full report is not available locally for this incident.</p>
              )}
            </div>
          )}

          <div className="dc-draft">
            <div className="dc-panel-head">
              <h2>{draft ? 'Draft rule' : activeRule ? 'Update the rule' : 'Create a rule'}</h2>
              <span className="dc-panel-tag">{draft ? `v${draft.version} · awaiting review` : 'Writes a reviewable file'}</span>
            </div>

            <Field label="Evidence source" htmlFor="dc-source">
              <select
                id="dc-source"
                value={sourceIncidentId}
                onChange={(event) => {
                  setSourceIncidentId(event.target.value);
                  setDraft(null);
                  setDraftIssues([]);
                }}
              >
                <option value={DEMO_INCIDENT_ID}>Demonstration incident · bundled fixture</option>
                {incidents
                  .filter((item) => item.id !== DEMO_INCIDENT_ID)
                  .map((item) => (
                    <option key={item.id} value={item.id}>{item.title} · {item.status}</option>
                  ))}
              </select>
            </Field>

            <div className="dc-field-row">
              <Field label="Allocation (connections)" htmlFor="dc-allocation">
                <input
                  id="dc-allocation"
                  type="number"
                  min="1"
                  value={allocation}
                  onChange={(event) => setAllocation(event.target.value)}
                  aria-invalid={!(Number(allocation) > 0)}
                />
              </Field>
              <Field label="Reviewer" htmlFor="dc-reviewer">
                <input id="dc-reviewer" value={reviewer} onChange={(event) => setReviewer(event.target.value)} />
              </Field>
            </div>
            {!(Number(allocation) > 0) && (
              <p className="dc-field-error" role="alert">Enter the service's reserved connection count before creating a rule.</p>
            )}
            <Field label="Allocation source" htmlFor="dc-allocation-source">
              <input
                id="dc-allocation-source"
                value={allocationSource}
                onChange={(event) => setAllocationSource(event.target.value)}
              />
            </Field>

            <div className="dc-actions">
              <button type="button" className="hw-btn" onClick={handleCreateDraft} disabled={busy !== null || !(Number(allocation) > 0)}>
                {busy === 'draft' ? <Loader2 size={12} className="animate-spin" /> : <FileCode2 size={12} />}
                Create draft rule
              </button>
              <button
                type="button"
                className="hw-btn dark"
                onClick={handleAdopt}
                disabled={busy !== null || !draft || !(Number(allocation) > 0) || !allocationSource.trim() || !reviewer.trim() || draftIssues.some(issue => !['allocation', 'allocation-source'].includes(issue.code))}
              >
                {busy === 'adopt' ? <Loader2 size={12} className="animate-spin" /> : <Lock size={12} />}
                Review &amp; adopt
              </button>
            </div>

            {reviewInvalidated && (
              <p className="dc-field-error">
                Evidence or rule inputs changed after adoption, so the review no longer covers them. Create a new draft version.
              </p>
            )}

            {draft && (
              <div className="dc-draft-card">
                <p className="dc-draft-title">
                  {draft.rule_id} v{draft.version} · <strong>awaiting review</strong>
                </p>
                {draftIssues.length > 0 ? (
                  <ul className="dc-issues">
                    {draftIssues.map((issue) => <li key={issue.code}>{issue.message}</li>)}
                  </ul>
                ) : (
                  <p className="dc-muted dc-small">
                    Evidence and allocation recorded. Adopting writes the active rule; merge it to the base branch to enforce it in CI.
                  </p>
                )}
              </div>
            )}
          </div>
        </section>

        {/* ── center: proposed configuration ── */}
        <section className="dc-panel" aria-labelledby="dc-config-title">
          <div className="dc-panel-head">
            <h2 id="dc-config-title">Proposed configuration</h2>
            <span className="dc-panel-tag">{lineCount} lines</span>
          </div>

          <div className="dc-cases" role="group" aria-label="Demonstration cases">
            {DEMO_CASES.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => applyCase(item)}
                className={`dc-case ${caseId === item.id ? 'active' : ''}`}
                aria-pressed={caseId === item.id}
              >
                <span>{item.label}</span>
                <em>{item.description}</em>
              </button>
            ))}
          </div>
          <p className="dc-muted dc-small">Demo configurations and incidents are bundled fixtures, not production data.</p>

          <Field label="File" htmlFor="dc-path">
            <input id="dc-path" value={path} onChange={(event) => setPath(event.target.value)} />
          </Field>

          <div className="dc-tabs" role="tablist" aria-label="Configuration view">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'proposed'}
              className={tab === 'proposed' ? 'active' : ''}
              onClick={() => setTab('proposed')}
            >
              Proposed file
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'diff'}
              className={tab === 'diff' ? 'active' : ''}
              onClick={() => setTab('diff')}
            >
              Changes vs base
            </button>
          </div>

          {tab === 'proposed' ? (
            <div className="dc-editor">
              <div className="dc-gutter" ref={gutterRef} aria-hidden="true">
                {Array.from({ length: lineCount }, (_, index) => (
                  <span key={index} className={flaggedLine === index + 1 ? 'flag' : ''}>{index + 1}</span>
                ))}
              </div>
              <textarea
                className="dc-code"
                value={code}
                spellCheck={false}
                wrap="off"
                aria-label="Proposed deployment configuration"
                onChange={(event) => {
                  setCode(event.target.value);
                  setCaseId(null);
                  if (preview) setPreview(null);
                }}
                onScroll={(event) => { if (gutterRef.current) gutterRef.current.scrollTop = event.target.scrollTop; }}
              />
            </div>
          ) : (
            <div className="dc-diff" role="table" aria-label="Changes from base revision">
              {diffRows.map((row, index) => (
                <div
                  key={`${row.type}-${index}`}
                  className={`dc-diff-row dc-diff-${row.type} ${flaggedLine && (row.headNo === flaggedLine) ? 'flag' : ''}`}
                  role="row"
                >
                  <span className="dc-diff-no">{row.baseNo || ''}</span>
                  <span className="dc-diff-no">{row.headNo || ''}</span>
                  <span className="dc-diff-sign">{row.type === 'add' ? '+' : row.type === 'del' ? '−' : ' '}</span>
                  <code>{row.text || ' '}</code>
                </div>
              ))}
              {diffRows.every((row) => row.type === 'same') && (
                <p className="dc-muted dc-small">No changes from the base revision.</p>
              )}
            </div>
          )}

          {preview ? (
            <div className="dc-preview-banner">
              <span>
                Preview: pool set to <code>{preview.value}</code> on line {preview.lineNumber || '—'}. Keep or discard it from the result panel.
              </span>
            </div>
          ) : (
            <p className="dc-muted dc-small">
              Editing this file clears the previous verdict. The check always reads the complete proposed file above.
            </p>
          )}
        </section>

        {/* ── right: result ── */}
        <section className="dc-panel dc-panel-result" aria-labelledby="dc-result-title">
          <div className="dc-panel-head">
            <h2 id="dc-result-title">Result</h2>
            <StatePill state={checkState} compact />
          </div>
          <div className="dc-result-scroll">
            <VerdictPanel
              state={checkState}
              result={result}
              error={apiError}
              rule={activeRule}
              revision={result?.file?.revision}
              stale={stale}
              checking={evaluating}
              preview={preview}
              onRetry={() => runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: activeRule })}
              onCheck={() => runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: activeRule })}
              onPreviewFix={handlePreviewFix}
              onApplyPreview={() => setPreview(null)}
              onDiscardPreview={handleDiscardPreview}
            />
          </div>
          <div className="dc-result-foot">
            <button type="button" className="dc-link" onClick={resetDemo}>
              <RotateCcw size={12} /> Reset demo
            </button>
            <span className="dc-muted dc-small">
              {rules.length} rule file{rules.length === 1 ? '' : 's'} on disk
            </span>
          </div>
        </section>
      </div>
    </div>
  );
}

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import {
  ShieldCheck, ShieldAlert, FileWarning, CheckCircle2, AlertTriangle,
  Loader2, Play, Lock, Quote, ArrowRight, Database, WifiOff, GitPullRequest,
  ClipboardCopy, Terminal, FileCode2, BadgeCheck,
} from 'lucide-react';
import { guardrailService, incidentService } from '../services/api';

const DEMO_INCIDENT_ID = 'INC-2026-03-14-CHECKOUT-POOL';
const RULE_ID = 'checkout-db-pool-budget';

/* ── demonstration fixtures (checked into demo/checkout-api) ─────────────── */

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
          env:
            - name: DB_HOST
              value: "postgres-primary"
            - name: DB_POOL_SIZE
              value: "15"`;

const FIXED = UNSAFE.replace('value: "15"', 'value: "9"');

const REPLICA_ONLY = UNSAFE.replace('replicas: 13', 'replicas: 20');

const NO_POOL = `apiVersion: apps/v1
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
          env:
            - name: DB_HOST
              value: "postgres-primary"
            - name: DB_POOL_SIZE
              valueFrom:
                configMapKeyRef:
                  name: checkout-config
                  key: db_pool_size`;

const DUPLICATE = UNSAFE.replace(
  '            - name: DB_POOL_SIZE\n              value: "15"',
  '            - name: DB_POOL_SIZE\n              value: "15"\n            - name: DB_POOL_SIZE\n              value: "3"',
);

const FIXTURES = [
  {
    id: 'unsafe',
    label: '1 · Unsafe rollout',
    hint: '13 replicas + 4 surge × 15',
    expect: 'FAIL · 255 > 160',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: UNSAFE,
    base: BASE,
  },
  {
    id: 'fixed',
    label: '2 · Corrected deployment',
    hint: 'same rollout, pool 9',
    expect: 'PASS · 153 ≤ 160',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: FIXED,
    base: BASE,
  },
  {
    id: 'replicas',
    label: '3 · Replica-only diff',
    hint: 'pool unchanged at 15',
    expect: 'FAIL · 360 > 160',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: REPLICA_ONLY,
    base: BASE,
  },
  {
    id: 'external',
    label: '4 · Pool from ConfigMap',
    hint: 'value not rendered',
    expect: 'REVIEW REQUIRED',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: NO_POOL,
    base: BASE,
  },
  {
    id: 'duplicate',
    label: '5 · Duplicate pool key',
    hint: 'two conflicting values',
    expect: 'REVIEW REQUIRED',
    path: 'deploy/prod/checkout-api/deployment.yaml',
    content: DUPLICATE,
    base: BASE,
  },
];

function describeFailure(err) {
  const status = err?.response?.status;
  const detail = err?.response?.data?.detail;
  if (detail) return `The guardrail API rejected the request (${status}): ${detail}`;
  if (status >= 500) {
    return `The guardrail API is not answering (HTTP ${status}). Start it with "uvicorn app.main:app --port 8000" and try again.`;
  }
  if (status) return `The guardrail API returned HTTP ${status}.`;
  return 'Could not reach the guardrail API. Start it with "uvicorn app.main:app --port 8000" and try again.';
}

const revisionKey = ({ path, content, baseContent, rule }) =>
  JSON.stringify([path, content, baseContent, rule?.rule_id, rule?.version]);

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

function StepBar({ adopted, result, stale, hasError }) {
  const steps = [
    { label: 'incident', done: true },
    { label: 'draft rule', done: Boolean(adopted) },
    { label: 'review + adopt', done: Boolean(adopted) },
    {
      label: 'PR check',
      done: Boolean(result) && !stale && !hasError,
      active: Boolean(adopted) && !result,
    },
  ];
  return (
    <div className="gr-stepbar">
      {steps.map((step, index) => (
        <span key={step.label} className={`gr-step ${step.done ? 'done' : ''} ${step.active ? 'active' : ''}`}>
          <em>{index + 1}</em> {step.label}
        </span>
      ))}
    </div>
  );
}

function VerdictCard({ result, stale, error, rule, revision, onRun, evaluating }) {
  if (!rule) {
    return (
      <div className="gr-verdict gr-verdict-review">
        <div className="gr-verdict-head">
          <FileWarning size={18} />
          <div className="gr-verdict-text">
            <span className="gr-verdict-label">NO ADOPTED RULE</span>
            <span className="gr-verdict-rule">a rule must be reviewed and adopted before a verdict exists</span>
          </div>
        </div>
        <div className="gr-error">
          <strong>Nothing to enforce</strong>
          <p>Draft a rule from the incident evidence on the left, then adopt it. There is no default connection budget.</p>
        </div>
      </div>
    );
  }

  if (stale) {
    return (
      <div className="gr-verdict gr-verdict-review">
        <div className="gr-verdict-head">
          <FileWarning size={18} />
          <div className="gr-verdict-text">
            <span className="gr-verdict-label">CHECK REQUIRED</span>
            <span className="gr-verdict-rule">
              rule {rule.rule_id} v{rule.version} · allocation {rule.allocation}
            </span>
          </div>
        </div>
        <div className="gr-error gr-error-warn">
          <strong>This verdict no longer matches the screen</strong>
          <p>
            The configuration or the rule changed after the last evaluation, so the previous result was discarded.
            Run the check to get a verdict for the current revision.
          </p>
          <button type="button" className="hw-btn gr-inline-run" onClick={onRun} disabled={evaluating}>
            {evaluating ? <Loader2 size={11} className="animate-spin" /> : <Play size={11} />}
            Run check
          </button>
        </div>
      </div>
    );
  }

  const tone = error ? 'error' : result?.verdict === 'FAIL' ? 'fail' : result?.verdict === 'PASS' ? 'pass' : 'review';
  const VerdictIcon = error ? WifiOff : tone === 'fail' ? ShieldAlert : tone === 'pass' ? ShieldCheck : FileWarning;
  const calc = result?.calculation;

  return (
    <div className={`gr-verdict gr-verdict-${tone}`}>
      <div className="gr-verdict-head">
        <VerdictIcon size={18} />
        <div className="gr-verdict-text">
          <span className="gr-verdict-label">
            {error ? 'CHECK FAILED' : result ? result.verdict.replace('_', ' ') : evaluating ? 'EVALUATING…' : 'CHECK REQUIRED'}
          </span>
          <span className="gr-verdict-rule">
            rule {rule.rule_id} v{rule.version} · allocation {rule.allocation}
          </span>
        </div>
      </div>

      {error ? (
        <div className="gr-error">
          <strong>No verdict produced</strong>
          <p>{error}</p>
        </div>
      ) : !result ? (
        <div className="gr-error gr-error-warn">
          <strong>The current revision has not been checked</strong>
          <p>Run the guardrail to evaluate this configuration against the adopted rule.</p>
        </div>
      ) : (
        <>
          <div className="gr-math">
            <span className="hw-label">required connections</span>
            <code>{calc?.math || '—'}</code>
          </div>

          {calc && (
            <div className="gr-verdict-grid">
              <div>
                <em>peak pods</em>
                <span>{calc.planned_pods}</span>
              </div>
              <div>
                <em>pool / pod</em>
                <span>{calc.connections_per_pod}</span>
              </div>
              <div>
                <em>required</em>
                <span>{calc.required_connections}</span>
              </div>
              <div>
                <em>{calc.headroom < 0 ? 'over by' : 'spare'}</em>
                <span>{Math.abs(calc.headroom)}</span>
              </div>
            </div>
          )}

          <p className="gr-surge">
            <span className="hw-label">surge</span> {calc?.surge_reason}
          </p>
          <p className="gr-surge">
            <span className="hw-label">what changed</span> {result.change?.summary}
          </p>

          {result.verdict === 'NEEDS_REVIEW' ? (
            <div className="gr-missing">
              <AlertTriangle size={12} />
              <div>
                <strong>Review required</strong>
                {(result.checks || []).map((check) => (
                  <p key={check.code}>{check.message}</p>
                ))}
              </div>
            </div>
          ) : (
            result.flagged && (
              <div className="gr-flag">
                <span className="hw-label">
                  offending setting {result.flagged.setting} · line {result.flagged.line_number}
                </span>
                <code>
                  <span className="gr-flag-no">{result.flagged.line_number}</span>
                  {result.flagged.text}
                </code>
              </div>
            )
          )}

          {calc?.suggestion && (
            <div className="gr-fix">
              <span className="hw-label">configuration that fits this allocation</span>
              <code>{calc.suggestion.setting}</code>
              <p>{calc.suggestion.math}</p>
              <p className="gr-fix-note">{calc.suggestion.explanation}</p>
            </div>
          )}

          <div className="gr-quote">
            <Quote size={11} className="gr-quote-mark" />
            <div>
              <span className="hw-label">
                source incident {result.evidence?.incident_id} · {result.evidence?.reference}
              </span>
              <p>{result.evidence?.quote || 'No evidence recorded for this rule.'}</p>
            </div>
          </div>

          {result.local_command && (
            <div className="gr-cmd">
              <span className="hw-label">verify locally</span>
              <code>{result.local_command}</code>
              <button
                type="button"
                className="gr-copy"
                onClick={() => navigator.clipboard?.writeText(result.local_command)}
                aria-label="Copy local verification command"
              >
                <ClipboardCopy size={11} />
              </button>
            </div>
          )}

          <div className="gr-verdict-foot">
            <span>
              deterministic · input {revision || result.file?.revision} · rule v{rule.version}
            </span>
          </div>
        </>
      )}
    </div>
  );
}

/* ── main view ───────────────────────────────────────────────────────────── */

export default function GuardrailCheck() {
  const [demo, setDemo] = useState(null);
  const [incidents, setIncidents] = useState([]);
  const [incidentSource, setIncidentSource] = useState(DEMO_INCIDENT_ID);
  const [selectedEvent, setSelectedEvent] = useState(null);

  const [allocation, setAllocation] = useState('160');
  const [allocationSource, setAllocationSource] = useState(
    '160 of postgres-primary max_connections reserved for checkout (capacity review 2026-03-10)',
  );
  const [namespace, setNamespace] = useState('prod');
  const [deployment, setDeployment] = useState('checkout-api');
  const [container, setContainer] = useState('checkout-api');
  const [reviewer, setReviewer] = useState('@oncall-lead');

  const [draft, setDraft] = useState(null);
  const [draftIssues, setDraftIssues] = useState([]);
  const [draftMeta, setDraftMeta] = useState(null);
  const [adoptedSignature, setAdoptedSignature] = useState(null);
  const [busy, setBusy] = useState(null);
  const [notice, setNotice] = useState(null);

  const [rules, setRules] = useState([]);
  const [activeRule, setActiveRule] = useState(null);

  const [fixture, setFixture] = useState(FIXTURES[0].id);
  const [path, setPath] = useState(FIXTURES[0].path);
  const [code, setCode] = useState(FIXTURES[0].content);
  const [baseContent, setBaseContent] = useState(FIXTURES[0].base);

  const [result, setResult] = useState(null);
  const [resultKey, setResultKey] = useState(null);
  const [evaluating, setEvaluating] = useState(false);
  const [checkError, setCheckError] = useState(null);

  const gutterRef = useRef(null);
  const seqRef = useRef(0);

  const inputsSignature = JSON.stringify({
    incidentSource, selectedEvent, allocation, allocationSource, namespace, deployment, container, reviewer,
  });
  const reviewInvalidated = Boolean(adoptedSignature) && adoptedSignature !== inputsSignature;

  const lineCount = code.split('\n').length;
  const currentKey = revisionKey({ path, content: code, baseContent, rule: activeRule });
  const stale = Boolean(result) && resultKey !== currentKey;
  const flaggedLine = stale ? null : result?.flagged?.line_number ?? null;

  const runCheck = useCallback(async ({ nextPath, nextCode, nextBase, rule }) => {
    if (!rule) return;
    const seq = ++seqRef.current;
    const key = revisionKey({ path: nextPath, content: nextCode, baseContent: nextBase, rule });
    setEvaluating(true);
    setCheckError(null);
    try {
      const data = await guardrailService.evaluate({
        rule_id: rule.rule_id,
        version: rule.version,
        path: nextPath,
        content: nextCode,
        base_path: nextPath,
        base_content: nextBase,
      });
      if (seq !== seqRef.current) return; // a newer request superseded this one
      setResult(data);
      setResultKey(key);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setResult(null);
      setResultKey(key);
      setCheckError(describeFailure(err));
    } finally {
      if (seq === seqRef.current) setEvaluating(false);
    }
  }, []);

  const refreshRules = useCallback(async () => {
    const listing = await guardrailService.rules();
    setRules(listing.rules || []);
    return listing.rules || [];
  }, []);

  useEffect(() => {
    let alive = true;
    (async () => {
      try {
        const [incident, listing] = await Promise.all([
          guardrailService.demoIncident(),
          guardrailService.rules(),
        ]);
        if (!alive) return;
        setDemo(incident);
        setSelectedEvent(incident.evidence_event_id || incident.events?.[0]?.id || null);
        setRules(listing.rules || []);

        const adopted = (listing.rules || []).find(
          (rule) => rule.rule_id === RULE_ID && rule.status === 'active' && rule.review?.status === 'reviewed',
        );
        if (adopted) {
          setActiveRule(adopted);
          runCheck({ nextPath: FIXTURES[0].path, nextCode: FIXTURES[0].content, nextBase: FIXTURES[0].base, rule: adopted });
        } else {
          setNotice({
            kind: 'warn',
            text: 'No adopted rule found under .dejavu/rules — draft one from the incident evidence, then adopt it.',
          });
        }
      } catch (err) {
        if (!alive) return;
        setCheckError(describeFailure(err));
      }
      try {
        const list = await incidentService.list();
        if (alive) setIncidents(Array.isArray(list) ? list : []);
      } catch {
        /* the demonstration fixture is enough when the incident store is not configured */
      }
    })();
    return () => { alive = false; };
  }, [runCheck]);

  const applyFixture = (next) => {
    setFixture(next.id);
    setPath(next.path);
    setCode(next.content);
    setBaseContent(next.base);
    setNotice({ kind: 'info', text: `${next.label} loaded (demonstration fixture) · expected ${next.expect}` });
    runCheck({ nextPath: next.path, nextCode: next.content, nextBase: next.base, rule: activeRule });
  };

  const handleDraft = async () => {
    setBusy('draft');
    setNotice(null);
    try {
      const payload = {
        incident_id: incidentSource === DEMO_INCIDENT_ID ? DEMO_INCIDENT_ID : incidentSource,
        event_id: selectedEvent,
        allocation: Number(allocation) > 0 ? Number(allocation) : null,
        allocation_source: allocationSource,
        namespace,
        deployment,
        container,
        rule_id: RULE_ID,
      };
      const data = await guardrailService.draft(payload);
      setDraft(data.rule);
      setDraftIssues(data.issues || []);
      setDraftMeta(data);
      setNotice({
        kind: data.ready_for_review ? 'ok' : 'warn',
        text: data.ready_for_review
          ? `Draft ${data.filename} created from ${data.incident_source} incident evidence. Review it, then adopt.`
          : 'Draft created, but it is not ready: resolve the listed problems before adopting.',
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
        rule: draft,
        reviewed_by: [reviewer],
        pull_request: 'local review',
      });
      const listing = await refreshRules();
      const saved = listing.find(
        (rule) => rule.rule_id === data.rule.rule_id && rule.version === data.rule.version,
      ) || {
        rule_id: data.rule.rule_id,
        version: data.rule.version,
        status: data.rule.status,
        review: data.rule.review,
        allocation: data.rule.allocation.connections,
        target: data.rule.target,
      };
      setActiveRule(saved);
      setAdoptedSignature(inputsSignature);
      setDraft(null);
      setDraftIssues([]);
      setNotice({
        kind: 'ok',
        text: `Adopted ${data.rule.rule_id} v${data.rule.version} by ${reviewer}. Commit the file so CI enforces it: ${data.commit_command}`,
      });
      runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: saved });
    } catch (err) {
      setNotice({ kind: 'error', text: `Could not adopt the rule. ${describeFailure(err)}` });
    } finally {
      setBusy(null);
    }
  };

  const events = demo?.events || [];

  return (
    <div className="gr-shell">
      <div className="gr-topbar">
        <div className="gr-ident">
          <ShieldCheck size={15} />
          <div>
            <h1 className="gr-title">PR / Deploy Guardrail</h1>
            <p className="gr-sub">
              A verified outage becomes a reviewed rule, and every rollout is checked against the connections that service may actually hold.
            </p>
          </div>
        </div>
        <div className="gr-topbar-meta">
          <span className="mono-tag">
            <span className={`led ${stale || !result ? 'warn' : result.verdict === 'FAIL' ? 'crit' : result.verdict === 'PASS' ? 'ok' : 'warn'}`} />
            {stale ? 'CHECK REQUIRED' : result?.verdict || 'IDLE'}
          </span>
          <span className="mono-tag">
            {activeRule ? `${activeRule.rule_id} v${activeRule.version} · ${activeRule.allocation} conns` : 'no adopted rule'}
          </span>
          <span className="screw" aria-hidden="true" />
        </div>
      </div>

      <StepBar adopted={activeRule} result={result} stale={stale} hasError={checkError} />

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
        {/* ── 1 · incident evidence → rule ── */}
        <section className="hw-bay gr-panel">
          <PanelHead led="warn" title="incident → rule" detail="rule source" icon={Quote} />

          <label className="gr-field">
            <span className="hw-label">incident</span>
            <select
              value={incidentSource}
              onChange={(event) => {
                setIncidentSource(event.target.value);
                setSelectedEvent(null);
              }}
            >
              {demo && <option value={demo.id}>{demo.title} · demonstration fixture</option>}
              {incidents
                .filter((incident) => incident.id !== demo?.id)
                .map((incident) => (
                  <option key={incident.id} value={incident.id}>
                    {incident.title} · {incident.status}
                  </option>
                ))}
            </select>
          </label>
          {incidentSource === demo?.id && (
            <p className="gr-hint">
              <FileWarning size={11} /> Demonstration fixture bundled with the repository — not live production data.
            </p>
          )}

          <div className="gr-evidence">
            <span className="hw-label">recorded evidence</span>
            {events.length === 0 && <p className="gr-hint">This incident has no recorded events in the local view.</p>}
            {events.map((event) => (
              <button
                key={event.id}
                type="button"
                onClick={() => setSelectedEvent(event.id)}
                className={`gr-evidence-row ${selectedEvent === event.id ? 'active' : ''}`}
              >
                <em>{event.type} · {event.actor}</em>
                <span>{event.content}</span>
              </button>
            ))}
          </div>

          <div className="gr-limit">
            <div className="gr-limit-head">
              <span className="hw-label">verified allocation</span>
              <span className="mono-tag">{activeRule ? `adopted: ${activeRule.allocation}` : 'unresolved'}</span>
            </div>
            <div className="gr-limit-row">
              <code className="gr-param">connections</code>
              <span className="gr-op">≤</span>
              <input
                className="gr-limit-input"
                type="number"
                min="1"
                step="1"
                value={allocation}
                onChange={(event) => setAllocation(event.target.value)}
                aria-label="Verified connection allocation"
              />
              <span className="mono-tag">reserved</span>
            </div>
            <input
              className="gr-text-input"
              value={allocationSource}
              onChange={(event) => setAllocationSource(event.target.value)}
              aria-label="Allocation source"
            />
            <div className="gr-target-row">
              <input value={namespace} onChange={(e) => setNamespace(e.target.value)} aria-label="Namespace" />
              <input value={deployment} onChange={(e) => setDeployment(e.target.value)} aria-label="Deployment" />
              <input value={container} onChange={(e) => setContainer(e.target.value)} aria-label="Container" />
            </div>

            <div className="gr-actions">
              <button type="button" onClick={handleDraft} disabled={busy !== null} className="hw-btn">
                {busy === 'draft' ? <Loader2 size={12} className="animate-spin" /> : <FileCode2 size={12} />}
                {busy === 'draft' ? 'Drafting…' : 'Create draft rule'}
              </button>
              <button
                type="button"
                onClick={handleAdopt}
                disabled={busy !== null || !draft || draftIssues.length > 0}
                className="hw-btn dark gr-approve"
              >
                {busy === 'adopt' ? <Loader2 size={12} className="animate-spin" /> : <Lock size={12} />}
                {busy === 'adopt' ? 'Adopting…' : 'Review & adopt'}
              </button>
            </div>
            <label className="gr-field gr-field-inline">
              <span className="hw-label">reviewer</span>
              <input value={reviewer} onChange={(e) => setReviewer(e.target.value)} aria-label="Reviewer" />
            </label>

            {reviewInvalidated && (
              <p className="gr-hint gr-hint-warn">
                <AlertTriangle size={11} /> Evidence or rule inputs changed after adoption — the adopted rule no longer
                reflects them. Create a new draft version before relying on this review.
              </p>
            )}

            {draft && (
              <div className="gr-rule">
                <div className="gr-rule-head">
                  <span className="mono-tag">draft · {draft.rule_id} v{draft.version}</span>
                  <span className="mono-tag">{draft.status}</span>
                </div>
                {draftIssues.length > 0 && (
                  <ul className="gr-rule-issues">
                    {draftIssues.map((issue) => (
                      <li key={issue.code}>{issue.code}: {issue.message}</li>
                    ))}
                  </ul>
                )}
                <pre className="gr-json">{JSON.stringify(draft, null, 2)}</pre>
                {draftMeta?.next_step && <p className="gr-hint">{draftMeta.next_step}</p>}
              </div>
            )}

            {activeRule && (
              <div className="gr-rule gr-rule-active">
                <div className="gr-rule-head">
                  <BadgeCheck size={12} />
                  <span className="mono-tag">adopted · {activeRule.rule_id} v{activeRule.version}</span>
                </div>
                <p className="gr-hint">
                  reviewed by {(activeRule.review?.reviewed_by || []).join(', ') || '—'} · allocation {activeRule.allocation} ·
                  enforced after this file is merged to the base branch.
                </p>
              </div>
            )}
          </div>
        </section>

        {/* ── 2 · proposed change ── */}
        <section className="hw-bay gr-panel">
          <PanelHead led="live" title="proposed change" detail={`${lineCount} lines`} icon={GitPullRequest} />

          <div className="gr-presets">
            {FIXTURES.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => applyFixture(item)}
                className={`gr-preset ${fixture === item.id ? 'active' : ''}`}
                title={`${item.hint} · ${item.expect}`}
              >
                <span>{item.label}</span>
                <em>{item.hint}</em>
              </button>
            ))}
          </div>
          <p className="gr-hint gr-fixture-note">
            <FileWarning size={11} /> Demonstration fixtures: edit any value below and a judge can inspect the new verdict.
          </p>

          <label className="gr-field">
            <span className="hw-label">file path</span>
            <input value={path} onChange={(e) => setPath(e.target.value)} aria-label="Proposed file path" />
          </label>

          <div className="gr-editor">
            <div className="gr-gutter" ref={gutterRef} aria-hidden="true">
              {Array.from({ length: lineCount }, (_, index) => (
                <span key={index} className={flaggedLine === index + 1 ? 'flag' : ''}>{index + 1}</span>
              ))}
            </div>
            <textarea
              className="gr-code"
              value={code}
              spellCheck={false}
              wrap="off"
              onChange={(event) => {
                setCode(event.target.value);
                setFixture(null);
              }}
              onScroll={(event) => { if (gutterRef.current) gutterRef.current.scrollTop = event.target.scrollTop; }}
              aria-label="Proposed deployment change"
            />
          </div>

          <div className="gr-run-row">
            <button
              type="button"
              onClick={() => runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: activeRule })}
              disabled={evaluating || !activeRule}
              className="hw-btn dark gr-run"
            >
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
            led={stale || !result ? 'warn' : result?.verdict === 'FAIL' ? 'crit' : result?.verdict === 'PASS' ? 'ok' : 'warn'}
            title="deterministic verdict"
            icon={ShieldCheck}
          />
          <div className="gr-verdict-scroll">
            <VerdictCard
              result={result}
              stale={stale}
              error={checkError}
              rule={activeRule}
              revision={result?.file?.revision}
              onRun={() => runCheck({ nextPath: path, nextCode: code, nextBase: baseContent, rule: activeRule })}
              evaluating={evaluating}
            />
          </div>
          {rules.length > 0 && (
            <p className="gr-hint gr-rule-dir">
              <Terminal size={11} /> rules on disk: {rules.map((rule) => `${rule.rule_id} v${rule.version}`).join(', ')}
            </p>
          )}
        </section>
      </div>
    </div>
  );
}

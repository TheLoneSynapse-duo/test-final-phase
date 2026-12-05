import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ShieldCheck, FileClock, Archive, RefreshCw, ArrowRight, ExternalLink,
  ChevronDown, ChevronRight, AlertTriangle, Loader2,
} from 'lucide-react';
import { guardrailService } from '../services/api';

function statusOf(rule, newestVersion) {
  if (rule.source === 'drafts' || rule.status === 'draft') return 'draft';
  if (rule.status === 'active' && rule.review?.status !== 'reviewed') return 'unreviewed';
  if (rule.status === 'active' && rule.version === newestVersion) return 'active';
  return 'superseded';
}

const STATUS_LABEL = {
  draft: 'Awaiting review',
  unreviewed: 'Not reviewed',
  active: 'Active rule',
  superseded: 'Superseded',
};

const STATUS_ICON = {
  draft: FileClock,
  unreviewed: AlertTriangle,
  active: ShieldCheck,
  superseded: Archive,
};

function formatDate(value) {
  if (!value) return '—';
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, {
    year: 'numeric', month: 'short', day: 'numeric',
  });
}

function RuleCard({ rule, previous, selected, onSelect, onOpenDeployCheck }) {
  const Icon = STATUS_ICON[rule.status];
  return (
    <article className={`rv-card rv-card-${rule.status} ${selected ? 'selected' : ''}`}>
      <button type="button" className="rv-card-head" onClick={onSelect} aria-expanded={selected}>
        <span className="rv-card-icon"><Icon size={15} /></span>
        <span className="rv-card-title">
          <strong>{rule.title || rule.rule_id}</strong>
          <span className="rv-meta">{rule.rule_id} v{rule.version}</span>
        </span>
        <span className={`rv-badge rv-badge-${rule.status}`}>{STATUS_LABEL[rule.status]}</span>
        {selected ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
      </button>

      {selected && (
        <div className="rv-card-body">
          <dl className="rv-facts">
            <div><dt>Allocation</dt><dd>{rule.allocation ?? '—'} connections</dd></div>
            <div><dt>Service</dt><dd>{rule.target?.namespace}/{rule.target?.deployment}/{rule.target?.container}</dd></div>
            <div><dt>Incident</dt><dd>{rule.incident?.title || '—'}</dd></div>
            <div><dt>Resolved</dt><dd>{formatDate(rule.incident?.resolved_at)}</dd></div>
            <div><dt>Review</dt><dd>{(rule.review?.reviewed_by || []).join(', ') || 'not reviewed yet'}</dd></div>
            <div><dt>Written</dt><dd>{rule.source_path?.split(/[\\/]/).pop() || '—'}</dd></div>
            <div>
              <dt>Checks</dt>
              <dd>
                {(rule.manifests || []).length > 0
                  ? rule.manifests.join(', ')
                  : 'no manifest declared — the check cannot run'}
              </dd>
            </div>
          </dl>

          {rule.evidence?.quote ? (
            <blockquote className="rv-quote">
              <p>{rule.evidence.quote}</p>
              <footer>{rule.evidence.reference}</footer>
            </blockquote>
          ) : (
            <p className="rv-warning"><AlertTriangle size={12} /> No evidence is recorded, so this rule cannot be trusted as a constraint.</p>
          )}

          {rule.allocation_source && (
            <p className="rv-note"><strong>Allocation source.</strong> {rule.allocation_source}</p>
          )}

          {rule.assumptions?.length > 0 && (
            <div className="rv-assumptions">
              <span>Capacity assumptions</span>
              <ul>{rule.assumptions.map((item) => <li key={item}>{item}</li>)}</ul>
            </div>
          )}

          {previous && (
            <div className="rv-history">
              <span>Changed from v{previous.version}</span>
              <ul>
                <li>
                  {previous.allocation !== rule.allocation
                    ? <>Allocation {previous.allocation} → <strong>{rule.allocation}</strong>: {rule.review?.pull_request || 'review'} </> 
                    : <>Allocation unchanged at {rule.allocation}</>}
                </li>
                {previous.evidence?.quote !== rule.evidence?.quote && (
                  <li>Evidence was updated for this version.</li>
                )}
                {previous.review?.reviewed_by?.join() !== rule.review?.reviewed_by?.join() && (
                  <li>Reviewers: {(previous.review?.reviewed_by || []).join(', ') || '—'} → {(rule.review?.reviewed_by || []).join(', ') || '—'}</li>
                )}
              </ul>
            </div>
          )}

          {rule.problems?.length > 0 && (
            <ul className="rv-problems">
              {rule.problems.map((problem) => <li key={problem.code}>{problem.message}</li>)}
            </ul>
          )}

          {rule.status === 'draft' && (
            <button type="button" className="hw-btn" onClick={onOpenDeployCheck}>
              Review &amp; adopt in Deploy check <ArrowRight size={12} />
            </button>
          )}
        </div>
      )}
    </article>
  );
}

export default function RulesView({ onOpenDeployCheck }) {
  const [rules, setRules] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [selected, setSelected] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const listing = await guardrailService.rules();
      setRules(listing.rules || []);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Could not load rules from the guardrail API.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const grouped = useMemo(() => {
    const byId = new Map();
    for (const rule of rules) {
      const list = byId.get(rule.rule_id) || [];
      list.push(rule);
      byId.set(rule.rule_id, list);
    }
    const entries = [];
    for (const [ruleId, list] of byId) {
      const adopted = list.filter((item) => item.source !== 'drafts' && item.status === 'active');
      const newest = adopted.reduce((max, item) => Math.max(max, item.version), 0);
      const items = list
        .map((item) => ({ ...item, status: statusOf(item, newest) }))
        .sort((a, b) => b.version - a.version);
      entries.push({ ruleId, items });
    }
    return entries.sort((a, b) => a.ruleId.localeCompare(b.ruleId));
  }, [rules]);

  const counts = useMemo(() => {
    const flat = grouped.flatMap((group) => group.items);
    return {
      active: flat.filter((item) => item.status === 'active').length,
      review: flat.filter((item) => item.status === 'draft' || item.status === 'unreviewed').length,
      history: flat.filter((item) => item.status === 'superseded').length,
    };
  }, [grouped]);

  return (
    <div className="rv-shell">
      <header className="dc-header">
        <div className="dc-header-ident">
          <h1>Rules</h1>
          <p>Adopted capacity rules, drafts awaiting review, and the version history behind each limit.</p>
        </div>
        <div className="dc-header-actions">
          <div className="dc-meta">
            <span><em>Active</em> {counts.active}</span>
            <span><em>Awaiting review</em> {counts.review}</span>
            <span><em>History</em> {counts.history}</span>
          </div>
          <button type="button" className="hw-btn" onClick={load} disabled={loading}>
            {loading ? <Loader2 size={12} className="animate-spin" /> : <RefreshCw size={12} />}
            Refresh
          </button>
          <button type="button" className="hw-btn dark" onClick={onOpenDeployCheck}>
            Deploy check <ArrowRight size={12} />
          </button>
        </div>
      </header>

      {error && <div className="dc-notice dc-notice-error" role="alert">{error}</div>}

      {!loading && rules.length === 0 && !error && (
        <div className="rv-empty">
          <h2>No rules yet</h2>
          <p>Open Deploy check, create a draft from incident evidence, and adopt it. Adopted rules are written to <code>.dejavu/rules/</code> and survive a refresh.</p>
          <button type="button" className="hw-btn dark" onClick={onOpenDeployCheck}>Open Deploy check</button>
        </div>
      )}

      {grouped.map((group) => (
        <section key={group.ruleId} className="rv-group">
          <div className="rv-group-head">
            <h2>{group.ruleId}</h2>
            <span className="rv-meta">{group.items.length} version{group.items.length === 1 ? '' : 's'}</span>
          </div>
          {group.items.map((rule) => {
            const previous = group.items.find((item) => item.version === rule.version - 1) || null;
            const key = `${rule.rule_id}:v${rule.version}:${rule.source}`;
            return (
              <RuleCard
                key={key}
                rule={rule}
                previous={previous}
                selected={selected === key}
                onSelect={() => setSelected(selected === key ? null : key)}
                onOpenDeployCheck={onOpenDeployCheck}
              />
            );
          })}
        </section>
      ))}

      <footer className="rv-foot">
        <span>
          Rule files are the CI authority. A draft becomes enforceable only after review and merge to the base branch.
        </span>
        <button type="button" className="dc-link" onClick={onOpenDeployCheck}>
          <ExternalLink size={12} /> Inspect a proposed change
        </button>
      </footer>
    </div>
  );
}

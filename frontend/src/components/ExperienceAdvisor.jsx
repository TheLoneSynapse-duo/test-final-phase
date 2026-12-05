import React, { useState, useEffect } from 'react';
import { advisorService } from '../services/api';
import wsService from '../services/websocket';
import './ExperienceAdvisor.css';

const errorText = e => e.response?.data?.detail || 'Companion unavailable. Check the backend connection.';
const sourceUrl = value => /^https?:\/\//i.test(value || '') ? value : null;

export function LessonReview({ experienceId }) {
  const [review, setReview] = useState(null);
  const [form, setForm] = useState({ reviewer: '', service: '', environment: '', notes: '' });
  const [key, setKey] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    setReview(null); setError(''); setKey('');
    advisorService.review(experienceId).then(data => {
      if (!active) return;
      setReview(data);
      setForm({ reviewer: data.reviewer || '', service: data.service || '', environment: data.environment || '', notes: data.notes || '' });
    }).catch(e => { if (active) setError(errorText(e)); });
    return () => { active = false; };
  }, [experienceId]);
  const save = async approved => {
    setBusy(true); setError('');
    try {
      const result = await advisorService.saveReview(experienceId, { ...form, approved }, key);
      setReview(result); setKey('');
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  const field = name => ({ value: form[name], onChange: e => setForm(old => ({ ...old, [name]: e.target.value })) });
  return <section className="lesson-companion" aria-label="Lesson approval">
    <h3>Use in live incidents</h3>
    <p>Approval: <strong>{review?.status || 'loading'}</strong>. Requires evidence and source attribution. Advice does not block deployments.</p>
    {review?.reviewer && <p>Reviewed by {review.reviewer} · {new Date(review.reviewed_at).toLocaleString()}</p>}
    {review?.storage_mode === 'temporary local memory' && <p role="status">Temporary local mode: approvals are lost when the backend restarts.</p>}
    <label>Reviewer label<input {...field('reviewer')} maxLength={80} autoComplete="off" /></label>
    <label>Approved service<input {...field('service')} placeholder="checkout-api" pattern="[a-zA-Z0-9._-]+" maxLength={100} /></label>
    <label>Approved environment<input {...field('environment')} placeholder="prod" pattern="[a-zA-Z0-9._-]+" maxLength={60} /></label>
    <label>Review notes<textarea {...field('notes')} maxLength={1000} /></label>
    <label>Workspace review key<input type="password" value={key} onChange={e => setKey(e.target.value)} autoComplete="off" /></label>
    <small>The backend checks this workspace key. The reviewer label is attribution, not a verified account. The key is cleared after saving.</small>
    {error && <p role="alert">{String(error)}</p>}
    <div className="companion-buttons">
      <button type="button" onClick={() => save(true)} disabled={busy || !key || !form.service || !form.environment || !form.reviewer.trim()}>Approve lesson</button>
      <button type="button" onClick={() => save(false)} disabled={busy || !key || !review?.reviewer}>Revoke approval</button>
    </div>
  </section>;
}

export default function ExperienceAdvisor({ incidentId, resolved, onOpenLesson }) {
  const [context, setContext] = useState({ service: '', environment: '', technology_tags: [], enabled: true });
  const [warnings, setWarnings] = useState([]);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState('');
  useEffect(() => {
    let active = true;
    setWarnings([]); setError(''); setLoadError(''); setNotice(''); setLoaded(false);
    setContext({ service: '', environment: '', technology_tags: [], enabled: true });
    advisorService.context(incidentId).then(data => {
      if (active) { setContext({ service: '', environment: '', technology_tags: [], enabled: true, ...data }); setLoaded(true); }
    }).catch(e => { if (active) setError(errorText(e)); });
    const load = async () => {
      try { const data = await advisorService.warnings(incidentId); if (active) { setWarnings(data); setLoadError(''); } }
      catch (e) { if (active) setLoadError(errorText(e)); }
    };
    load();
    const timer = setInterval(load, 10000);
    const offWarning = wsService.on('experience_warning', d => { if (d.data?.incident_id === incidentId) load(); });
    const offStatus = wsService.on('experience_advisor_status', d => { if (active && d.data?.incident_id === incidentId) setError(d.data?.error || 'Lesson matching unavailable'); });
    return () => { active = false; clearInterval(timer); offWarning(); offStatus(); };
  }, [incidentId]);
  const save = async e => {
    e.preventDefault(); setBusy(true); setError(''); setNotice('');
    try {
      const data = await advisorService.saveContext(incidentId, {
        service: context.service.trim(), environment: context.environment.trim(),
        technology_tags: context.technology_tags, enabled: context.enabled,
      });
      setContext(data); setNotice('Scope saved. New actions will be checked against approved lessons.');
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  const feedback = async (id, value) => {
    setBusy(true); setError('');
    try {
      const data = await advisorService.feedback(id, value);
      setWarnings(old => old.map(w => w.id === id ? { ...w, ...data } : w));
    } catch (e) { setError(errorText(e)); }
    finally { setBusy(false); }
  };
  return <section className="lesson-companion incident-companion" aria-label="Incident companion">
    <details open>
      <summary>Incident companion · {warnings.filter(w => w.review_state === 'approved' && w.feedback !== 'irrelevant').length} relevant lessons</summary>
      <p>Choose this incident’s scope. New actions are compared with reviewed lessons; recorded advice remains available after reconnecting.</p>
      <form onSubmit={save} className="companion-scope">
        <label>Incident service<input required value={context.service} onChange={e => setContext(old => ({ ...old, service: e.target.value }))} placeholder="checkout-api" pattern="[a-zA-Z0-9._-]+" maxLength={100} /></label>
        <label>Incident environment<input required value={context.environment} onChange={e => setContext(old => ({ ...old, environment: e.target.value }))} placeholder="prod" pattern="[a-zA-Z0-9._-]+" maxLength={60} /></label>
        <label>Incident technologies<input value={context.technology_tags.join(', ')} onChange={e => setContext(old => ({ ...old, technology_tags: e.target.value.split(',').map(t => t.trimStart()).slice(0, 20) }))} placeholder="postgresql, kubernetes" maxLength={800} /></label>
        <label className="companion-toggle"><input type="checkbox" checked={context.enabled} onChange={e => setContext(old => ({ ...old, enabled: e.target.checked }))} /> Check new actions</label>
        <button disabled={busy || !loaded || resolved} type="submit">Save companion scope</button>
      </form>
      {context.storage_mode === 'temporary local memory' && <p>Temporary local mode: scope, warnings and feedback are lost on backend restart.</p>}
      {error && <p role="alert">{String(error)}</p>}
      {loadError && <p role="alert">{String(loadError)}</p>}
      {notice && <p role="status">{notice}</p>}
      {!warnings.length && <p>No recorded lesson matches. A match requires an approved lesson, matching scope and technical evidence in a new action.</p>}
      {warnings.map(w => <article key={w.id} className={`companion-warning ${w.feedback === 'irrelevant' ? 'dismissed' : ''}`}>
        <strong>{w.title}</strong><span className="companion-advisory">Advisory only</span>
        {w.review_state !== 'approved' && <p role="status">No longer active: {w.review_state?.replaceAll('_', ' ')}. Review the source before using this advice.</p>}
        <p>{w.match_mode} · Matched terms: {w.matched_terms.join(', ')}</p>
        <p><b>Recorded risky action:</b> {w.recorded_action || 'Not specified'}</p>
        <p><b>Evidence:</b> {w.evidence}</p>
        <p><b>Recorded resolution:</b> {w.resolution}</p>
        <ul>{w.prevention_checklist.map((item, i) => <li key={i}>{item}</li>)}</ul>
        <p>Source: {w.source.author} · {w.source.source_type} · {sourceUrl(w.source.original_url) ? <a href={w.source.original_url} target="_blank" rel="noopener noreferrer">Original report</a> : w.source.reference}</p>
        <small>Reviewed by {w.reviewer} for {w.service}/{w.environment}. Shared team feedback: {w.feedback || 'none'}.</small>
        <div className="companion-buttons">
          <button onClick={() => onOpenLesson(w.experience_id)}>Open lesson</button>
          <button disabled={busy} aria-pressed={w.feedback === 'useful'} onClick={() => feedback(w.id, 'useful')}>Useful</button>
          <button disabled={busy} aria-pressed={w.feedback === 'irrelevant'} onClick={() => feedback(w.id, 'irrelevant')}>Irrelevant</button>
        </div>
      </article>)}
    </details>
  </section>;
}

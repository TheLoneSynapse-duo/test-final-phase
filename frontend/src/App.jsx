import React, { useState, useEffect, useCallback, useRef } from 'react';
import { format, formatDistanceToNow } from 'date-fns';
import { motion, AnimatePresence } from 'framer-motion';
import {
  Brain, AlertTriangle, CheckCircle, Clock, Zap, Activity, Image, Loader2,
  X, ChevronRight, MessageSquare, Monitor, Lightbulb, Eye, FileText, Download,
  Database, Plus, Sparkles, ArrowRight, TrendingUp, Shield, ShieldCheck, Users, Play,
  Terminal, Radio, Flame, Network, GitBranch, ArrowUp, BookOpen
} from 'lucide-react';
import { incidentService, eventService, postmortemService, demoService, predictionService, experienceService } from './services/api';
import Experiences from './components/Experiences';
import wsService from './services/websocket';
import PredictionModal from './components/PredictionModal';
import ScreenFlash from './components/ScreenFlash';
import PipelineStrip from './components/PipelineStrip';
import CausalGraph from './components/CausalGraph';
import GuardrailCheck from './components/GuardrailCheck';
import RulesView from './components/RulesView';
import ExperienceAdvisor from './components/ExperienceAdvisor';

const typeConfig = {
  action: { icon: Zap, color: '#60a5fa', glow: 'rgba(59,130,246,0.35)', label: 'Action' },
  hypothesis: { icon: Lightbulb, color: '#c084fc', glow: 'rgba(168,85,247,0.35)', label: 'Hypothesis' },
  observation: { icon: Eye, color: '#fbbf24', glow: 'rgba(245,158,11,0.35)', label: 'Observation' },
  outcome: { icon: CheckCircle, color: '#34d399', glow: 'rgba(16,185,129,0.35)', label: 'Outcome' },
  intervention: { icon: Brain, color: '#f87171', glow: 'rgba(239,68,68,0.35)', label: 'Intervention' },
};

const sourceConfig = {
  slack: { icon: MessageSquare, color: '#a5b4fc', label: 'Slack' },
  screen: { icon: Monitor, color: '#5eead4', label: 'Screen' },
  agent: { icon: Brain, color: '#f87171', label: 'Agent' },
};

const containerVariants = {
  hidden: { opacity: 0 },
  visible: { opacity: 1, transition: { staggerChildren: 0.04, delayChildren: 0.05 } },
};

const itemVariants = {
  hidden: { opacity: 0, y: 14, scale: 0.98 },
  visible: { opacity: 1, y: 0, scale: 1, transition: { duration: 0.35, ease: [0.16, 1, 0.3, 1] } },
};

const tabContentVariants = {
  hidden: { opacity: 0, y: 10 },
  visible: { opacity: 1, y: 0, transition: { duration: 0.3, ease: [0.16, 1, 0.3, 1] } },
  exit: { opacity: 0, y: -6, transition: { duration: 0.18 } },
};

export default function App() {
  const [incidents, setIncidents] = useState([]);
  const [currentIncident, setCurrentIncident] = useState(null);
  const [events, setEvents] = useState([]);
  const [predictions, setPredictions] = useState([]);
  const [postmortem, setPostmortem] = useState(null);
  const [loading, setLoading] = useState(false);
  const [activeTab, setActiveTab] = useState('timeline');
  // Three destinations: the deploy check opens first, the war room and rules are one click away.
  const [nav, setNav] = useState(() => new URLSearchParams(window.location.search).has('experience') ? 'experiences' : 'deploy');
  const [focusIncidentId, setFocusIncidentId] = useState(null);
  const [showNewModal, setShowNewModal] = useState(false);
  const [seeding, setSeeding] = useState(false);
  const [replaying, setReplaying] = useState(false);
  const [scenarioRunning, setScenarioRunning] = useState(false);
  const [toast, setToast] = useState(null);
  const [predictionModal, setPredictionModal] = useState(null);
  const [alertOpen, setAlertOpen] = useState(false);
  const [aiAnalysis, setAiAnalysis] = useState(null);
  const [analyzing, setAnalyzing] = useState(false);
  const [flashTrigger, setFlashTrigger] = useState(0);
  const contentRef = useRef(null);
  const seenPredictionIds = useRef(new Set());
  const dismissedPredictionIds = useRef(new Set());
  const lastModalCloseTime = useRef(0);
  const hasAutoShownPredictionModal = useRef(false);
  // Flips true once the first prediction fetch for the booted incident returns,
  // so a live socket push can raise the alert but the initial load never does.
  const bootReadyRef = useRef(false);
  // Mirror of the selected incident for callbacks that must stay stable
  // (websocket handlers) while still reading the current selection.
  const activeIncidentRef = useRef(null);
  useEffect(() => { activeIncidentRef.current = currentIncident; }, [currentIncident]);
  const parseSafeDate = useCallback((value) => {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }, []);

  const fetchIncidents = useCallback(async () => {
    try {
      const data = await incidentService.list();
      const normalized = Array.isArray(data) ? data : [];
      setIncidents(normalized);
    } catch (e) { console.error(e); }
  }, []);

  // Reset seen/dismissed predictions when switching incidents
  useEffect(() => {
    seenPredictionIds.current = new Set();
    dismissedPredictionIds.current = new Set();
    hasAutoShownPredictionModal.current = false;
    bootReadyRef.current = false;
    setPredictionModal(null);
    setAlertOpen(false);
    // Predictions belong to the incident that produced them — never carry
    // the previous incident's forecast into the receipt, scope or alert.
    setPredictions([]);
  }, [currentIncident?.id]);

  const mergePredictions = useCallback((prev, incoming) => {
    const list = Array.isArray(incoming) ? incoming : [incoming];
    const map = new Map((prev || []).map(p => [p.id, p]));
    for (const p of list) {
      if (!p?.id) continue;
      map.set(p.id, { ...(map.get(p.id) || {}), ...p });
    }
    return Array.from(map.values()).sort((a, b) => {
      const ta = new Date(a.created_at || 0).getTime();
      const tb = new Date(b.created_at || 0).getTime();
      return ta - tb;
    });
  }, []);

  const openPredictionModal = useCallback((p) => {
    const inc = activeIncidentRef.current;
    if (!inc || inc.status !== 'active') return;
    if (!p?.id) return;
    // Only live forecasts raise the alert — a closed/resolved prediction must not.
    if (p.outcome) return;
    if (p.incident_id && inc.id && p.incident_id !== inc.id) return;
    if (hasAutoShownPredictionModal.current) return;
    // Don't reopen dismissed predictions
    if (dismissedPredictionIds.current.has(p.id)) return;
    // Don't reopen within 2s of closing (prevents flicker)
    if (Date.now() - lastModalCloseTime.current < 2000) return;
    // Don't reopen already-seen predictions
    if (seenPredictionIds.current.has(p.id)) return;

    seenPredictionIds.current.add(p.id);
    hasAutoShownPredictionModal.current = true;
    setPredictionModal(p);
    setAlertOpen(true);
    setFlashTrigger(prev => prev + 1);
  }, []);

  const closePredictionModal = useCallback(() => {
    if (predictionModal?.id) {
      dismissedPredictionIds.current.add(predictionModal.id);
    }
    lastModalCloseTime.current = Date.now();
    setPredictionModal(null);
    setAlertOpen(false);
  }, [predictionModal]);

  // Escape closes the cascade alert and it stays closed.
  useEffect(() => {
    if (!alertOpen && !predictionModal) return;
    const onKeyDown = (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); closePredictionModal(); }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [alertOpen, predictionModal, closePredictionModal]);

  // Poll fetch for predictions. This only fills state: an existing forecast
  // must never pop the cascade alert open on load, refresh or polling.
  useEffect(() => {
    if (!currentIncident) return;
    let cancelled = false;

    const poll = async () => {
      try {
        const preds = await predictionService.getByIncident(currentIncident.id);
        if (cancelled) return;
        setPredictions(prev => mergePredictions(prev, preds));
      } catch (e) { /* ignore */ }
      finally {
        if (!cancelled) bootReadyRef.current = true;
      }
    };

    poll();
    const interval = setInterval(poll, 5000);
    return () => { cancelled = true; clearInterval(interval); };
  }, [currentIncident?.id, mergePredictions]);

  // WebSocket listeners (global, runs once)
  useEffect(() => {
    fetchIncidents();
    wsService.connect().catch(() => {});
    const unsubEvent = wsService.on('event', (d) => setEvents(prev => [...prev, d.data]));
    const unsubPrediction = wsService.on('prediction', (d) => {
      setPredictions(prev => mergePredictions(prev, d.data));
      // Only a brand-new push after the initial load may raise the alert.
      if (bootReadyRef.current) openPredictionModal(d.data);
    });
    const unsubWarning = wsService.on('warning', (d) => {
      if (d?.data?.warning_message) {
        setToast({ message: d.data.warning_message, type: 'error' });
        setTimeout(() => setToast(null), 6000);
      }
    });
    const unsubIntervention = wsService.on('intervention', (d) => {
      if (d?.data?.event) {
        setEvents(prev => [...prev, d.data.event]);
      }
      if (d?.data?.message) {
        setToast({ message: 'DejaVu Ops posted a co-responder recommendation.', type: 'info' });
        setTimeout(() => setToast(null), 5000);
      }
    });
    const unsubPm = wsService.on('postmortem', (d) => setPostmortem(d.data));
    const unsubStatus = wsService.on('status_update', (d) => {
      if (d.data?.status === 'resolved') {
        setCurrentIncident(prev => prev ? { ...prev, status: 'resolved' } : prev);
      }
    });
    return () => { unsubEvent(); unsubPrediction(); unsubWarning(); unsubIntervention(); unsubPm(); unsubStatus(); wsService.disconnect(); };
  }, [fetchIncidents, openPredictionModal, mergePredictions]);

  const selectIncident = useCallback(async (id) => {
    setLoading(true);
    try {
      const incident = await incidentService.get(id);
      setCurrentIncident(incident);
      wsService.subscribeToIncident(id);
      const evts = await eventService.getByIncident(id);
      setEvents(evts);
      try { const pm = await postmortemService.get(id); setPostmortem(pm); } catch { setPostmortem(null); }
      setActiveTab('timeline');
      setAiAnalysis(null);
    } catch (e) { console.error(e); }
    finally { setLoading(false); }
  }, []);

  const createIncident = async (title) => {
    setLoading(true);
    try {
      const incident = await incidentService.create({ title });
      setIncidents(prev => [incident, ...prev]);
      setCurrentIncident(incident);
      setEvents([]); setPredictions([]); setPostmortem(null);
      setShowNewModal(false);
    } catch (e) { console.error(e); }
    finally { setLoading(false); }
  };

  const seedDemo = async () => {
    setSeeding(true);
    try {
      await demoService.seed();
      await fetchIncidents();
    } catch (e) { console.error(e); }
    finally { setSeeding(false); }
  };

  const startReplay = async () => {
    setReplaying(true);
    try {
      const result = await demoService.replay();
      if (result.incident_id) {
        await fetchIncidents();
        setToast({
          message: 'Demo replay started. Click the new incident in the sidebar.',
          type: 'info',
        });
        setTimeout(() => setToast(null), 5000);
      }
    } catch (e) { console.error(e); }
    finally { setReplaying(false); }
  };

  // One click: seed the historical precedent, stream a live incident through the
  // real pipeline, and jump the board onto it so the bays fill in live.
  const runDejaVuScenario = async () => {
    setScenarioRunning(true);
    try {
      const result = await demoService.dejavuScenario();
      if (!result?.incident_id) throw new Error('Scenario did not return an incident');
      await fetchIncidents();
      await selectIncident(result.incident_id);
      setToast({
        message: 'Déjà Vu scenario armed — watch the pipeline, scope and receipt fill in.',
        type: 'info',
      });
      setTimeout(() => setToast(null), 6000);
    } catch (e) {
      console.error(e);
      setToast({ message: 'Could not start the Déjà Vu scenario. Is the backend running?', type: 'error' });
      setTimeout(() => setToast(null), 6000);
    } finally {
      setScenarioRunning(false);
    }
  };

  const deleteIncident = async (id, e) => {
    e.stopPropagation();
    if (!window.confirm('Delete this incident and all its events?')) return;
    try {
      await incidentService.delete(id);
      setIncidents(prev => prev.filter(i => i.id !== id));
      if (currentIncident?.id === id) {
        setCurrentIncident(null);
        setEvents([]);
        setPredictions([]);
        setPostmortem(null);
      }
    } catch (e) { console.error(e); }
  };

  const submitEvent = async (text) => {
    if (!currentIncident) return;
    try {
      const result = await eventService.createText(currentIncident.id, text);
      if (result.events) {
        setEvents(prev => [...prev, ...result.events]);
      }
    } catch (e) { console.error(e); }
  };

  const submitImage = async (file) => {
    if (!currentIncident) return;
    try { await eventService.createImage(currentIncident.id, file); } catch (e) { console.error(e); }
  };

  const resolveIncident = async () => {
    if (!currentIncident) return;
    setLoading(true);
    try {
      const resolved = await incidentService.resolve(currentIncident.id);
      setCurrentIncident(prev => ({
        ...prev,
        status: 'resolved',
        resolved_at: resolved?.resolved_at ?? prev.resolved_at,
      }));
      // The backend regenerates a live draft in the background and pushes the
      // final report over the socket; re-read now so the panel shows the report
      // as a draft instead of silently presenting the pre-resolution text.
      if (postmortem) {
        try { setPostmortem(await postmortemService.get(currentIncident.id)); }
        catch { /* no report stored yet */ }
      }
    } catch (e) { console.error(e); }
    finally { setLoading(false); }
  };

  const generatePostmortem = async () => {
    if (!currentIncident) return;
    setLoading(true);
    try {
      const pm = await postmortemService.generate(currentIncident.id);
      setPostmortem(pm);
      setActiveTab('postmortem');
    } catch (e) {
      console.error(e);
      setToast({ message: 'Could not generate the post-mortem. Check the backend logs.', type: 'error' });
      setTimeout(() => setToast(null), 6000);
    } finally { setLoading(false); }
  };

  const exportMarkdown = async () => {
    if (!currentIncident) return;
    try {
      const md = await postmortemService.exportMarkdown(currentIncident.id);
      const blob = new Blob([md], { type: 'text/markdown' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = `postmortem.md`; a.click();
      URL.revokeObjectURL(url);
    } catch (e) { console.error(e); }
  };

  // Boot the machine on the most recent incident so the bays are reachable.
  const autoPickedRef = useRef(false);
  useEffect(() => {
    if (autoPickedRef.current || currentIncident || loading || incidents.length === 0) return;
    autoPickedRef.current = true;
    selectIncident(incidents[0].id);
  }, [incidents, currentIncident, loading, selectIncident]);

  // Keep every panel on the selected incident's own forecast, even if a stale
  // prediction from the previous incident is still in state.
  const incidentPredictions = currentIncident?.id
    ? predictions.filter(p => !p.incident_id || p.incident_id === currentIncident.id)
    : predictions;

  const stats = {
    total: events.length,
    actions: events.filter(e => e.type === 'action').length,
    observations: events.filter(e => e.type === 'observation').length,
    predictions: incidentPredictions.length,
  };

  const openPredictions = incidentPredictions.filter(p => !p.outcome);
  const latestPrediction = currentIncident?.status === 'active'
    ? (openPredictions[openPredictions.length - 1] || null)
    : null;

  const openAlertPanel = () => {
    setPredictionModal(latestPrediction);
    setAlertOpen(true);
  };
  const slackEvents = events.filter((e) => e.source === 'slack');
  const screenEvents = events.filter((e) => e.source === 'screen' || e.source === 'terminal');
  const boardMode = activeTab !== 'timeline';
  const tabDefs = [
    { id: 'timeline', label: 'Live Timeline', icon: Activity, count: events.length },
    { id: 'graph', label: 'Causal Graph', icon: Network, count: incidentPredictions.length },
    { id: 'analysis', label: 'AI Analysis', icon: Brain },
    { id: 'postmortem', label: 'Post-Mortem', icon: FileText },
  ];
  const severity = !currentIncident
    ? null
    : currentIncident.status === 'resolved'
      ? 'RESOLVED'
      : openPredictions.length > 0
        ? 'CRITICAL'
        : 'WARNING';
  // A report is never final until the incident is: keep the button live so a
  // draft can be refreshed by hand if the automatic regeneration fails.
  const postmortemLabel = !postmortem
    ? 'Generate post-mortem'
    : postmortem.is_draft
      ? 'Refresh draft'
      : 'Regenerate post-mortem';

  const runAiAnalysis = async () => {
    if (!currentIncident) return;
    setAnalyzing(true);
    try {
      const result = await eventService.getAnalysis(currentIncident.id);
      setAiAnalysis(result.analysis);
      setActiveTab('analysis');
    } catch (e) { console.error(e); }
    finally { setAnalyzing(false); }
  };

  return (
    <div className="app-shell">
      <ScreenFlash trigger={flashTrigger} />

      {/* ── chassis header ── */}
      <header className="chassis-top">
        <div className="brand-lockup">
          <span className="brand-emblem" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round">
              <path d="M12 2.4 21 7.2v9.6L12 21.6 3 16.8V7.2z" />
              <path d="M12 7.6 16.4 10v4L12 16.4 7.6 14v-4z" />
            </svg>
          </span>
          <div className="brand-text">
            <span className="brand-name">DejaVu Ops</span>
            <span className="brand-sub">vector computer</span>
          </div>
        </div>

        <span className="chassis-serial mono-tag">DV-04 · APEX SYNAPSE</span>

        <div className="chassis-vents" aria-hidden="true">
          {[...Array(9)].map((_, i) => <span key={i} />)}
        </div>

        <nav className="chassis-switch" aria-label="Workspace view">
          <button
            type="button"
            onClick={() => setNav('deploy')}
            className={`switch-btn ${nav === 'deploy' ? 'active' : ''}`}
            aria-pressed={nav === 'deploy'}
          >
            <Shield size={11} /> Deploy check
          </button>
          <button
            type="button"
            onClick={() => setNav('incidents')}
            className={`switch-btn ${nav === 'incidents' ? 'active' : ''}`}
            aria-pressed={nav === 'incidents'}
          >
            <Radio size={11} /> Incidents
          </button>
          <button
            type="button"
            onClick={() => setNav('rules')}
            className={`switch-btn ${nav === 'rules' ? 'active' : ''}`}
            aria-pressed={nav === 'rules'}
          >
            <ShieldCheck size={11} /> Rules
          </button>
          <button
            type="button"
            onClick={() => setNav('experiences')}
            className={`switch-btn ${nav === 'experiences' ? 'active' : ''}`}
            aria-pressed={nav === 'experiences'}
          >
            <BookOpen size={11} /> Experiences
          </button>
        </nav>

        <div className="chassis-status">
          <span className="mono-tag">
            <span className={`led ${severity === 'CRITICAL' ? 'crit' : severity === 'WARNING' ? 'warn' : severity === 'RESOLVED' ? 'ok' : ''}`} />
            {severity || 'STANDBY'}
          </span>
          <span className="screw" aria-hidden="true" />
        </div>
      </header>

      {/* Kept mounted: an edited configuration and an adopted rule survive navigation. */}
      <div className="gr-mount" style={{ display: nav === 'deploy' ? 'flex' : 'none' }}>
        <GuardrailCheck
          isVisible={nav === 'deploy'}
          focusIncidentId={focusIncidentId}
          onClearFocus={() => setFocusIncidentId(null)}
          onOpenIncidents={() => setNav('incidents')}
        />
      </div>

      {nav === 'rules' && <RulesView onOpenDeployCheck={() => setNav('deploy')} />}

      {nav === 'experiences' && <Experiences onOpenRules={() => setNav('rules')} />}

      {nav === 'incidents' && (currentIncident ? (boardMode ? (
        /* ── board mode: inside the processor ── */
        <div className="machine board">
          <main className="board">
            <div className="board-head">
              <div className="board-ident">
                <span className="hw-label">processor board · #{currentIncident.id?.slice(0, 8)}</span>
                <div className="board-title-row">
                  <h1 className="board-title">{currentIncident.title}</h1>
                  {severity && <span className={`status-pill status-${severity.toLowerCase()}`}>{severity}</span>}
                </div>
              </div>

              <nav className="segmented chassis-tabs">
                {tabDefs.map((tab) => (
                  <button
                    key={tab.id}
                    onClick={() => setActiveTab(tab.id)}
                    className={`tab-btn ${activeTab === tab.id ? 'active' : ''}`}
                  >
                    <tab.icon size={11} />
                    {tab.label}
                    {tab.count > 0 && <span className="tab-count">{tab.count}</span>}
                  </button>
                ))}
              </nav>

              <div className="board-actions">
                {currentIncident.status === 'active' && (
                  <button onClick={resolveIncident} disabled={loading} className="hw-btn danger">
                    <CheckCircle size={12} /> Resolve incident
                  </button>
                )}
                <button
                  onClick={generatePostmortem}
                  disabled={loading}
                  className="hw-btn"
                  title="Live draft while the incident is active — regenerated when it resolves"
                >
                  <Sparkles size={12} /> {postmortemLabel}
                </button>
              </div>
            </div>

            <div className="board-body" ref={contentRef}>
              {loading ? (
                <div className="board-loader">
                  <div className="pulse-node"><Brain size={22} style={{ color: 'var(--accent-bright)' }} /></div>
                  <span className="mono-tag">processing signal…</span>
                </div>
              ) : activeTab === 'graph' ? (
                <CausalGraph events={events} predictions={incidentPredictions} incident={currentIncident} />
              ) : activeTab === 'analysis' ? (
                <AiAnalysisView analysis={aiAnalysis} onAnalyze={runAiAnalysis} analyzing={analyzing} />
              ) : (
                <PostMortemView postmortem={postmortem} onExport={exportMarkdown} />
              )}
            </div>
          </main>
        </div>
      ) : (
        /* ── machine mode: left bays → engine → right outputs ── */
        <div className="machine">
          <svg className="pcb-layer" viewBox="0 0 1200 760" preserveAspectRatio="none" aria-hidden="true" style={{ pointerEvents: 'none' }}>
            <g className="pcb-base">
              <path d="M236 150 H286 L326 190 H420" />
              <path d="M236 330 H266 L306 370 H420" />
              <path d="M236 520 H296 L336 560 H420" />
              <path d="M780 150 H836 L876 190 H964" />
              <path d="M780 330 H816 L856 370 H964" />
              <path d="M780 520 H846 L886 560 H964" />
              <path d="M968 190 V300 M968 370 V470" />
            </g>
            <g key={events.length} className={`pcb-live tone-${(severity || 'warning').toLowerCase()}`}>
              <path className="pcb-pulse" d="M236 150 H286 L326 190 H420" />
              <path className="pcb-pulse" d="M236 330 H266 L306 370 H420" />
              <path className="pcb-pulse" d="M780 150 H836 L876 190 H964" />
              <path className="pcb-pulse" d="M780 520 H846 L886 560 H964" />
            </g>
          </svg>

          {/* LEFT BANK — input sensor bays */}
          <section className="bank bank-left">
            <div className="bank-label-row">
              <span className="hw-label">input bays</span>
              <span className="screw" aria-hidden="true" />
            </div>

            <div className="hw-bay input-bay">
              <div className="hw-bay-head">
                <span className="led live" />
                <span className="hw-label">slack stream</span>
                <Activity size={11} className="bay-icon" />
              </div>
              <div className="micro-display">{String(slackEvents.length).padStart(2, '0')} MSG · SYNC</div>
              <p className="bay-line">{slackEvents[slackEvents.length - 1]?.content || 'awaiting signal from #incidents'}</p>
            </div>

            <div className="hw-bay input-bay">
              <div className="hw-bay-head">
                <span className={`led ${screenEvents.length ? 'warn' : ''}`} />
                <span className="hw-label">terminal ocr</span>
                <FileText size={11} className="bay-icon" />
              </div>
              <div className="micro-display">{String(screenEvents.length).padStart(2, '0')} FRAME · REDACTED</div>
              <p className="bay-line">{screenEvents[screenEvents.length - 1]?.content || 'no terminal capture yet'}</p>
            </div>

            <div className="hw-bay selector-bay">
              <div className="hw-bay-head">
                <span className="led ok" />
                <span className="hw-label">incident selector</span>
                <span className="mono-tag ml-auto">{String(incidents.length).padStart(2, '0')}</span>
              </div>
              <div className="bay-scroll">
                {incidents.length === 0 ? (
                  <p className="bay-line">no incidents on record</p>
                ) : incidents.map((inc) => (
                  <div key={inc.id} className="relative incident-row-wrap">
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); selectIncident(inc.id); }}
                      className={`incident-row ${currentIncident?.id === inc.id ? 'active' : ''}`}
                      aria-pressed={currentIncident?.id === inc.id}
                    >
                      <div className="flex items-center gap-2">
                        <span className={`led ${inc.status === 'active' ? 'crit' : 'ok'}`} />
                        <span className="row-title truncate pr-4">{inc.title || 'Untitled incident'}</span>
                      </div>
                      <div className="row-meta">
                        <Clock size={9} />
                        {(() => {
                          const d = parseSafeDate(inc.started_at);
                          return d ? format(d, 'MMM d, HH:mm') : 'Unknown start';
                        })()}
                        <span>·</span>
                        <span>{inc.status || 'unknown'}</span>
                      </div>
                    </button>
                    <button
                      type="button"
                      onClick={(e) => { e.stopPropagation(); deleteIncident(inc.id, e); }}
                      className="incident-del"
                      title="Delete incident"
                      aria-label="Delete incident"
                    >
                      <X size={11} />
                    </button>
                  </div>
                ))}
              </div>
              <button
                type="button"
                onClick={runDejaVuScenario}
                disabled={scenarioRunning}
                className="hw-btn demo-run"
                title="Seed a failed historical action, then stream a live incident through the real pipeline"
              >
                {scenarioRunning
                  ? <Loader2 size={12} className="animate-spin" />
                  : <Zap size={12} />}
                {scenarioRunning ? 'Running scenario…' : 'Run Déjà Vu Demo'}
              </button>
              <div className="selector-foot">
                <button onClick={() => setShowNewModal(true)} className="hw-btn tiny">
                  <Plus size={11} /> New incident
                </button>
                {incidents.length === 0 && (
                  <button onClick={seedDemo} disabled={seeding} className="hw-btn tiny">
                    {seeding ? <Loader2 size={11} className="animate-spin" /> : <Database size={11} />} Demo
                  </button>
                )}
              </div>
            </div>
          </section>

          {/* CENTER CORE — the DejaVu engine */}
          <motion.section
            className="engine"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.35, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="engine-head">
              <span className="engine-name">THE DEJAVU ENGINE</span>
              <span className="engine-badge"><span className="led ok" /> MEMORY ONLINE</span>
              <span className="screw" aria-hidden="true" />
            </div>

            <div className="engine-screen">
              <div className="screen-top">
                <span className="hw-label">active incident</span>
                <span className="mono-tag">{openPredictions.length} OPEN PREDICTION{openPredictions.length === 1 ? '' : 'S'}</span>
              </div>

              <h1 className="engine-title">{currentIncident.title}</h1>

              <div className="engine-sub">
                {severity && <span className={`status-pill status-${severity.toLowerCase()}`}>{severity}</span>}
                <span className="mono-tag">#{currentIncident.id?.slice(0, 8)}</span>
                <span className="dot" />
                <span className="mono-tag">
                  {(() => {
                    const started = parseSafeDate(currentIncident.started_at);
                    const resolved = parseSafeDate(currentIncident.resolved_at);
                    if (resolved) return `RESOLVED ${formatDistanceToNow(resolved)} AGO`;
                    return started ? `STARTED ${formatDistanceToNow(started)} AGO` : 'START UNKNOWN';
                  })()}
                </span>
              </div>

              <PipelineStrip events={events} predictions={incidentPredictions} />
              <ExperienceAdvisor
                key={currentIncident.id}
                incidentId={currentIncident.id}
                resolved={currentIncident.status === 'resolved'}
                onOpenLesson={id => {
                  const url = new URL(window.location.href);
                  url.searchParams.set('experience', id);
                  window.history.replaceState(null, '', url);
                  setNav('experiences');
                }}
              />

              <div className="engine-actions">
                <button onClick={() => setActiveTab('graph')} className="hw-btn dark">
                  <Network size={12} /> Inspect causal graph
                </button>
                <button
                  onClick={() => { setFocusIncidentId(currentIncident.id); setNav('deploy'); }}
                  className="hw-btn"
                  title="Draft a capacity rule from this incident's recorded evidence"
                >
                  <Shield size={12} /> Create draft rule
                </button>
                {currentIncident.status === 'active' && (
                  <button onClick={resolveIncident} disabled={loading} className="hw-btn danger">
                    <CheckCircle size={12} /> Resolve incident
                  </button>
                )}
                <button
                  onClick={generatePostmortem}
                  disabled={loading}
                  className="hw-btn"
                  title="Live draft while the incident is active — regenerated when it resolves"
                >
                  <Sparkles size={12} /> {postmortemLabel}
                </button>
              </div>

              <div className={`scope tone-${(severity || 'warning').toLowerCase()}`} aria-hidden="true">
                <div className="scope-head">
                  <span className="hw-label">signal scope</span>
                  <span className="mono-tag">bus 01 · 45° · {events.length} pkts</span>
                </div>
                <svg className="scope-svg" viewBox="0 0 640 96" preserveAspectRatio="none">
                  <g className="scope-grid">
                    {[16, 32, 48, 64, 80].map((y) => (
                      <line key={`h${y}`} x1="0" y1={y} x2="640" y2={y} />
                    ))}
                    {[80, 160, 240, 320, 400, 480, 560].map((x) => (
                      <line key={`v${x}`} x1={x} y1="0" x2={x} y2="96" />
                    ))}
                  </g>
                  {(() => {
                    const list = events.slice(-24);
                    const step = 640 / Math.max(list.length - 1, 1);
                    const pts = list.length
                      ? list.map((e, i) => `${Math.round(i * step)},${Math.round(88 - Math.min(Math.max(e.confidence || 0.5, 0), 1) * 70)}`).join(' ')
                      : '0,80 640,80';
                    return (
                      <>
                        <polyline className="scope-glow" points={pts} />
                        <polyline className="scope-line" points={pts} />
                      </>
                    );
                  })()}
                </svg>
                <div className="scope-vents">
                  {[...Array(20)].map((_, i) => <span key={i} />)}
                </div>
              </div>
            </div>

            {/* thermal receipt */}
            <div className="receipt-wrap">
              <div className="receipt-slot" aria-hidden="true" />
              <motion.div
                key={`${latestPrediction?.id || 'none'}-${events.length}`}
                className="receipt receipt-tappable"
                onClick={openAlertPanel}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openAlertPanel(); }
                }}
                role="button"
                tabIndex={0}
                title="Inspect cascade alert"
                aria-label="Inspect cascade alert"
                initial={{ y: -42, opacity: 0 }}
                animate={{ y: 0, opacity: 1 }}
                transition={{ type: 'spring', stiffness: 160, damping: 20, mass: 0.8 }}
              >
                <div className="receipt-head">
                  <span>{latestPrediction ? 'CASCADE PREDICTION' : 'CORE READOUT'}</span>
                  <span>#{String(events.length).padStart(3, '0')}</span>
                </div>
                <div className="receipt-rule" />
                {latestPrediction ? (
                  <>
                    <p className="receipt-title">{latestPrediction.predicted_failure}</p>
                    <div className={`receipt-metrics ${currentIncident.status === 'resolved' ? 'ok' : ''}`}>
                      <span>{Math.round((latestPrediction.confidence || 0) * 100)}% CONFIDENCE</span>
                      <span>·</span>
                      <span>ETA ~{latestPrediction.time_to_failure_minutes ?? '—'} MIN</span>
                    </div>
                    <div className="receipt-row"><span>UPSTREAM</span><span>{(latestPrediction.causal_chain || []).length} SIGNALS</span></div>
                    <div className="receipt-row"><span>ACTION</span><span title={latestPrediction.suggested_action || 'inspect causal chain'}>{latestPrediction.suggested_action || 'inspect causal chain'}</span></div>
                  </>
                ) : (
                  <>
                    <p className="receipt-title">
                      {currentIncident.status === 'resolved' ? 'Incident resolved — all clear' : 'No active cascade prediction'}
                    </p>
                    <div className="receipt-metrics ok"><span>SYSTEM NOMINAL</span><span>·</span><span>{events.length} EVENTS LOGGED</span></div>
                    <div className="receipt-row"><span>MEMORY</span><span>{stats.predictions} PRIOR FORECAST{stats.predictions === 1 ? '' : 'S'}</span></div>
                  </>
                )}
                <div className="receipt-rule dashed" />
                <div className="receipt-foot">DEJAVU OPS · LOCAL REDACTION ON · {format(new Date(), 'HH:mm')}</div>
              </motion.div>
            </div>
          </motion.section>

          {/* RIGHT BANK — outputs */}
          <section className="bank bank-right">
            <div className="hw-bay">
              <div className="hw-bay-head">
                <span className="led live" />
                <span className="hw-label">telemetry</span>
                <span className="screw ml-auto" aria-hidden="true" />
              </div>
              <div className="telemetry-grid">
                <div className="telemetry-cell"><span>{events.length}</span><em>events</em></div>
                <div className="telemetry-cell"><span>{stats.actions}</span><em>actions</em></div>
                <div className="telemetry-cell"><span>{stats.predictions}</span><em>predictions</em></div>
              </div>
            </div>

            <div className="hw-bay timeline-bay">
              <div className="hw-bay-head">
                <span className="led live" />
                <span className="hw-label">live event timeline</span>
                <span className="mono-tag ml-auto">{String(events.length).padStart(2, '0')}</span>
              </div>
              <div className="bay-scroll">
                <TimelineView events={events} predictions={incidentPredictions} />
              </div>
            </div>

            <div className="hw-bay composer-bay">
              <div className="hw-bay-head">
                <span className="led" />
                <span className="hw-label">command input</span>
              </div>
              <div className="composer-dock">
                {currentIncident.status === 'active' ? (
                  <EventInput onSubmit={submitEvent} onSubmitImage={submitImage} disabled={loading} />
                ) : (
                  <div className="flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-[11px]" style={{ color: 'var(--ink-2)' }}>
                      <CheckCircle size={12} style={{ color: 'var(--success)' }} /> Incident resolved
                    </span>
                    {postmortem && (
                      <button onClick={exportMarkdown} className="hw-btn tiny">
                        <Download size={11} /> Export
                      </button>
                    )}
                  </div>
                )}
              </div>
            </div>
          </section>
        </div>
      )) : (
        <div className="machine machine-empty">
          <EmptyState onNew={() => setShowNewModal(true)} onSeed={seedDemo} onReplay={startReplay} seeding={seeding} replaying={replaying} />
        </div>
      ))}

      {/* Footer credit */}
      <footer className="app-footer font-mono">
        <span className="team">APEX SYNAPSE</span>
        <span className="sep">·</span>
        <span>HackWithHyderabad 4.0</span>
      </footer>

      <AnimatePresence>
        {showNewModal && <NewIncidentModal onClose={() => setShowNewModal(false)} onCreate={createIncident} />}
      </AnimatePresence>

      <PredictionModal
        prediction={predictionModal}
        incidentTitle={currentIncident?.title}
        incidentStatus={currentIncident?.status}
        events={events}
        onClose={closePredictionModal}
        isOpen={alertOpen || !!predictionModal}
      />

      <AnimatePresence>
        {toast && (
          <motion.div
            initial={{ opacity: 0, y: 20, scale: 0.95 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 10, scale: 0.98 }}
            className="fixed bottom-9 right-4 z-50"
          >
            <div className="flex items-center gap-2.5 px-3 py-2 rounded-md" style={{
              border: `1px solid ${toast.type === 'prediction' ? 'rgba(239,68,68,0.3)' : toast.type === 'error' ? 'rgba(245,158,11,0.3)' : 'var(--border)'}`,
              background: 'var(--elevated)',
              boxShadow: '0 8px 24px rgba(0,0,0,0.45)',
            }}>
              {toast.type === 'prediction' ? <AlertTriangle size={13} style={{ color: 'var(--danger)' }} /> : toast.type === 'error' ? <AlertTriangle size={13} style={{ color: 'var(--warning)' }} /> : <Brain size={13} style={{ color: 'var(--text-secondary)' }} />}
              <span className="text-[12px]" style={{ color: 'var(--text-primary)' }}>{toast.message}</span>
              <button onClick={() => setToast(null)} className="ml-2 hover:opacity-70 transition-opacity" style={{ color: 'var(--text-muted)' }}><X size={13} /></button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

function TimelineView({ events, predictions }) {
  const scrollRef = useRef(null);
  const activePredictions = (predictions || []).filter(p => !p.outcome);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [events.length, predictions.length]);

  return (
    <div className="max-w-[820px] mx-auto" ref={scrollRef}>
      {events.length === 0 ? (
        <div className="text-center py-20">
          <div className="w-9 h-9 rounded-md flex items-center justify-center mx-auto mb-4" style={{ background: 'var(--elevated)', border: '1px solid var(--border)' }}>
            <Activity size={16} style={{ color: 'var(--text-muted)' }} />
          </div>
          <p className="text-[12.5px] font-medium" style={{ color: 'var(--text-secondary)' }}>No events yet</p>
          <p className="text-[11.5px] mt-1" style={{ color: 'var(--text-muted)' }}>Submit an event below to get started</p>
        </div>
      ) : (
        <div className="timeline-container">
          <div className="timeline-axis" />
          <motion.div variants={containerVariants} initial="hidden" animate="visible" className="space-y-2">
            {events.map((evt, i) => {
              const tc = typeConfig[evt.type] || typeConfig.action;
              const sc = sourceConfig[evt.source] || sourceConfig.slack;
              const TypeIcon = tc.icon;
              const SourceIcon = sc.icon;
              return (
                <motion.div
                  key={evt.id || i}
                  variants={itemVariants}
                  className="relative"
                >
                  <div className={`timeline-node ${evt.type}`} />
                  <div className="timeline-card">
                    <div className="flex items-start gap-2.5">
                      <div className="event-icon">
                        <TypeIcon size={12} />
                      </div>
                      <div className="flex-1 min-w-0">
                        <div className="flex items-center gap-1.5 mb-1 flex-wrap">
                          <span className={`tag tag-${evt.type}`}>{tc.label}</span>
                          <span className={`tag tag-${evt.source}`}>
                            <SourceIcon size={9} /> {sc.label}
                          </span>
                          <span className="text-[10px] font-mono" style={{ color: 'var(--text-muted)' }}>
                            {format(new Date(evt.timestamp), 'HH:mm:ss')}
                          </span>
                        </div>
                        <p className="text-[12.5px] leading-relaxed" style={{ color: 'var(--text-primary)' }}>{evt.content}</p>
                        <div className="flex items-center gap-3 mt-2 text-[10.5px] font-mono" style={{ color: 'var(--text-muted)' }}>
                          <span className="flex items-center gap-1"><Users size={9} /> {evt.actor}</span>
                          {evt.confidence < 1 && <span>{Math.round(evt.confidence * 100)}% confidence</span>}
                        </div>
                      </div>
                    </div>
                  </div>
                </motion.div>
              );
            })}
          </motion.div>
        </div>
      )}
    </div>
  );
}

function EmptyState({ onNew, onSeed, onReplay, seeding, replaying }) {
  return (
    <div className="empty-state">
      <motion.div
        initial={{ opacity: 0, y: 20 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.6, ease: [0.16, 1, 0.3, 1] }}
        className="text-center max-w-lg px-6"
      >
        <div className="w-12 h-12 rounded-2xl flex items-center justify-center mx-auto mb-5" style={{ background: 'var(--card)', border: '1px solid var(--line)', boxShadow: 'var(--shadow-sm)' }}>
          <Brain size={20} style={{ color: 'var(--ink-2)' }} />
        </div>

        <h2 className="text-[20px] font-semibold mb-2" style={{ letterSpacing: '-0.02em' }}>Welcome to DejaVu Ops</h2>
        <p className="text-[12.5px] mb-8 leading-relaxed" style={{ color: 'var(--text-muted)' }}>
          An AI war-room teammate that remembers past outages so your team never repeats the same mistake twice.
        </p>

        <div className="flex gap-2 justify-center flex-wrap">
          <button onClick={onNew} className="btn btn-primary">
            <Plus size={13} /> Create incident
          </button>
          <button onClick={onReplay} disabled={replaying} className="btn btn-ghost">
            {replaying ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />}
            Replay demo
          </button>
          <button onClick={onSeed} disabled={seeding} className="btn btn-ghost">
            {seeding ? <Loader2 size={12} className="animate-spin" /> : <Database size={12} />}
            Load demo
          </button>
        </div>

        <motion.div
          initial={{ opacity: 0, y: 12 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.15 }}
          className="mt-10 grid grid-cols-3 gap-2 text-left"
        >
          {[
            { icon: Brain, label: 'Predictive', desc: 'Reasons forward across all signals' },
            { icon: Shield, label: 'Privacy first', desc: 'PII redaction before cloud' },
            { icon: TrendingUp, label: 'Self-improving', desc: 'Tracks prediction accuracy' },
          ].map((f) => (
            <div key={f.label} className="glass-card p-3">
              <f.icon size={13} style={{ color: 'var(--text-muted)' }} />
              <p className="text-[11.5px] font-medium mt-2">{f.label}</p>
              <p className="text-[10.5px] leading-relaxed mt-0.5" style={{ color: 'var(--text-muted)' }}>{f.desc}</p>
            </div>
          ))}
        </motion.div>
      </motion.div>
    </div>
  );
}

function EventInput({ onSubmit, onSubmitImage, disabled }) {
  const [text, setText] = useState('');
  const [submitting, setSubmitting] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!text.trim() || disabled) return;
    setSubmitting(true);
    try { await onSubmit(text.trim()); setText(''); }
    finally { setSubmitting(false); }
  };

  const handleImage = async (e) => {
    const file = e.target.files[0];
    if (!file || disabled) return;
    setSubmitting(true);
    try { await onSubmitImage(file); e.target.value = ''; }
    finally { setSubmitting(false); }
  };

  return (
    <form onSubmit={handleSubmit}>
      <div className="composer">
        <input
          type="text"
          value={text}
          onChange={e => setText(e.target.value)}
          placeholder="Add an event — action, observation or hypothesis…"
          disabled={disabled || submitting}
          className="composer-input"
        />
        <label className="composer-icon cursor-pointer" title="Attach a screenshot">
          <Image size={13} />
          <input type="file" accept="image/*" onChange={handleImage} className="hidden" disabled={disabled || submitting} />
        </label>
        <button
          type="submit"
          disabled={!text.trim() || disabled || submitting}
          className="composer-send"
          aria-label="Submit event"
        >
          {submitting ? <Loader2 size={13} className="animate-spin" /> : <ArrowUp size={13} />}
        </button>
      </div>
    </form>
  );
}

function AiAnalysisView({ analysis, onAnalyze, analyzing }) {
  return (
    <div className="max-w-3xl mx-auto">
      {!analysis ? (
        <motion.div initial={{ opacity: 0, scale: 0.98 }} animate={{ opacity: 1, scale: 1 }} className="text-center py-20">
          <div className="w-11 h-11 rounded-md flex items-center justify-center mx-auto mb-5" style={{ background: 'var(--elevated)', border: '1px solid var(--border)' }}>
            <Brain size={18} style={{ color: 'var(--text-secondary)' }} />
          </div>
          <h3 className="text-[15px] font-semibold mb-2">AI Incident Analysis</h3>
          <p className="text-[13px] mb-8 max-w-sm mx-auto leading-relaxed" style={{ color: 'var(--text-muted)' }}>
            Let Gemini analyze the incident events and speculate on root cause, patterns, and next steps.
          </p>
          <motion.button whileHover={{ scale: 1.03 }} whileTap={{ scale: 0.97 }} onClick={onAnalyze} disabled={analyzing} className="btn btn-primary">
            {analyzing ? <><Loader2 size={16} className="animate-spin" /> Analyzing...</> : <><Sparkles size={16} /> Analyze with AI</>}
          </motion.button>
        </motion.div>
      ) : (
        <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="space-y-5">
          <div className="flex items-center justify-between mb-2">
            <h2 className="text-[20px] font-bold gradient-text font-display">AI Analysis</h2>
            <motion.button whileHover={{ scale: 1.03 }} whileTap={{ scale: 0.97 }} onClick={onAnalyze} disabled={analyzing} className="btn btn-glow text-[12px]">
              {analyzing ? <Loader2 size={14} className="animate-spin" /> : <Sparkles size={14} />}
              Re-analyze
            </motion.button>
          </div>
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            className="glass-panel p-5"
          >
            <div className="flex items-center gap-2.5 mb-4">
              <div className="w-7 h-7 rounded-md flex items-center justify-center" style={{ background: 'var(--elevated)', border: '1px solid var(--border)' }}>
                <Brain size={14} style={{ color: 'var(--text-secondary)' }} />
              </div>
              <div>
                <span className="text-[12px] font-semibold" style={{ color: 'var(--text-secondary)' }}>Gemini analysis</span>
                <p className="text-[10px] font-mono mt-0.5" style={{ color: 'var(--text-muted)' }}>Generated just now</p>
              </div>
            </div>
            <div className="text-[13px] leading-[1.8] whitespace-pre-wrap" style={{ color: 'var(--text-primary)' }}>
              {analysis}
            </div>
          </motion.div>
        </motion.div>
      )}
    </div>
  );
}

function PostMortemView({ postmortem, onExport }) {
  if (!postmortem) {
    return (
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} className="text-center py-24">
        <div className="w-9 h-9 rounded-md flex items-center justify-center mx-auto mb-4" style={{ background: 'var(--elevated)', border: '1px solid var(--border)' }}>
          <FileText size={16} style={{ color: 'var(--text-muted)' }} />
        </div>
        <p className="text-[12.5px] font-medium" style={{ color: 'var(--text-secondary)' }}>No post-mortem generated yet</p>
        <p className="text-[11.5px] mt-1" style={{ color: 'var(--text-muted)' }}>Resolve the incident first, then generate one</p>
      </motion.div>
    );
  }

  const sections = [
    { title: 'Summary', icon: FileText, content: <p className="text-[13px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{postmortem.summary}</p> },
    {
      title: 'Timeline', icon: Clock,
      content: (
        <div className="space-y-4">
          {(postmortem.timeline || []).map((item, i) => (
            <motion.div
              key={i}
              initial={{ opacity: 0, x: -8 }}
              animate={{ opacity: 1, x: 0 }}
              transition={{ delay: i * 0.05 }}
              className="flex gap-4 items-start"
            >
              <div className="w-2.5 h-2.5 rounded-full mt-1.5 flex-shrink-0" style={{ background: 'var(--accent)', boxShadow: '0 0 8px var(--accent-glow)' }} />
              <div>
                <span className="text-[11px] font-mono font-semibold" style={{ color: 'var(--accent-bright)' }}>{item.time}</span>
                <p className="text-[12px] mt-1 leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{item.event}</p>
              </div>
            </motion.div>
          ))}
        </div>
      )
    },
    { title: 'Root Cause Hypothesis', icon: Flame, content: <p className="text-[13px] leading-relaxed" style={{ color: 'var(--text-secondary)' }}>{postmortem.root_cause_hypothesis}</p> },
    {
      title: 'Actions & Outcomes', icon: Zap,
      content: (
        <div className="space-y-4">
          {(postmortem.actions_and_outcomes || []).map((item, i) => (
            <motion.div key={i} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: i * 0.05 }} className="flex gap-3">
              <ArrowRight size={14} className="mt-0.5 flex-shrink-0" style={{ color: 'var(--accent)' }} />
              <div>
                <p className="text-[12px] font-semibold">{item.action}</p>
                <p className="text-[11px] mt-1" style={{ color: 'var(--text-muted)' }}>Outcome: {item.outcome}</p>
              </div>
            </motion.div>
          ))}
        </div>
      )
    },
    {
      title: 'Contributing Factors', icon: TrendingUp,
      content: (
        <ul className="space-y-2.5">
          {(postmortem.contributing_factors || []).map((f, i) => (
            <motion.li key={i} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: i * 0.05 }} className="flex items-start gap-2.5 text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              <ChevronRight size={12} className="mt-0.5 flex-shrink-0" style={{ color: 'var(--accent)' }} /> {f}
            </motion.li>
          ))}
        </ul>
      )
    },
    {
      title: 'Follow-up Action Items', icon: CheckCircle,
      content: (
        <ul className="space-y-2.5">
          {(postmortem.follow_up_items || []).map((item, i) => (
            <motion.li key={i} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: i * 0.05 }} className="flex items-start gap-2.5 text-[12px]">
              <input type="checkbox" className="mt-1 rounded" style={{ accentColor: 'var(--accent)' }} />
              <span style={{ color: 'var(--text-secondary)' }}>{item}</span>
            </motion.li>
          ))}
        </ul>
      )
    },
  ];

  if (postmortem.prediction_retrospective) {
    const pr = postmortem.prediction_retrospective;
    sections.push({
      title: 'Prediction Retrospective',
      icon: Brain,
      content: (
        <div className="space-y-5">
          {pr.most_predictive_signals && pr.most_predictive_signals.length > 0 && (
            <div>
              <p className="text-[12px] font-bold mb-2.5" style={{ color: 'var(--text-primary)' }}>Most Predictive Signals</p>
              <ul className="space-y-1.5">
                {pr.most_predictive_signals.map((s, i) => (
                  <li key={i} className="flex items-start gap-2.5 text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                    <ChevronRight size={12} className="mt-0.5 flex-shrink-0" style={{ color: 'var(--accent)' }} /> {s}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {pr.most_accurate_prediction && (
            <div>
              <p className="text-[12px] font-bold mb-1.5" style={{ color: 'var(--text-primary)' }}>Most Accurate Prediction</p>
              <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>{pr.most_accurate_prediction}</p>
            </div>
          )}
          {pr.earlier_prediction_opportunity && (
            <div>
              <p className="text-[12px] font-bold mb-1.5" style={{ color: 'var(--text-primary)' }}>Earlier Prediction Opportunity</p>
              <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>{pr.earlier_prediction_opportunity}</p>
            </div>
          )}
          {pr.missed_signals && pr.missed_signals.length > 0 && (
            <div>
              <p className="text-[12px] font-bold mb-2.5" style={{ color: 'var(--text-primary)' }}>Missed Signals</p>
              <ul className="space-y-1.5">
                {pr.missed_signals.map((s, i) => (
                  <li key={i} className="flex items-start gap-2.5 text-[12px]" style={{ color: 'var(--text-secondary)' }}>
                    <ChevronRight size={12} className="mt-0.5 flex-shrink-0" style={{ color: 'var(--warning)' }} /> {s}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )
    });
  }

  return (
    <motion.div variants={containerVariants} initial="hidden" animate="visible" className="max-w-3xl mx-auto space-y-5">
      <motion.div variants={itemVariants} className="flex items-center justify-between gap-3 mb-2">
        <h2 className="text-[20px] font-bold gradient-text font-display">Post-Mortem Report</h2>
        <div className="flex items-center gap-3">
          {postmortem.is_draft && (
            <span className="pm-draft" title="This report covers the incident so far and is regenerated when the incident resolves">
              live draft · refreshes on resolve
            </span>
          )}
          <motion.button whileHover={{ scale: 1.03 }} whileTap={{ scale: 0.97 }} onClick={onExport} className="btn btn-glow text-[12px]">
            <Download size={14} /> Export Markdown
          </motion.button>
        </div>
      </motion.div>
      {sections.map((section, i) => (
        <motion.div
          key={i}
          variants={itemVariants}
          className="pm-section"
        >
          <h3><section.icon size={16} style={{ color: 'var(--accent-bright)' }} /> {section.title}</h3>
          {section.content}
        </motion.div>
      ))}
    </motion.div>
  );
}

function NewIncidentModal({ onClose, onCreate }) {
  const [title, setTitle] = useState('');
  const [loading, setLoading] = useState(false);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!title.trim()) return;
    setLoading(true);
    try { await onCreate(title.trim()); }
    finally { setLoading(false); }
  };

  return (
    <motion.div
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      className="modal-overlay"
      onClick={onClose}
    >
      <motion.div
        initial={{ opacity: 0, scale: 0.92, y: 16 }}
        animate={{ opacity: 1, scale: 1, y: 0 }}
        exit={{ opacity: 0, scale: 0.96, y: 8 }}
        transition={{ duration: 0.3, ease: [0.16, 1, 0.3, 1] }}
        className="glass-panel p-6 w-full max-w-md"
        style={{ background: 'var(--surface)', boxShadow: '0 18px 50px rgba(0,0,0,0.55)' }}
        onClick={e => e.stopPropagation()}
      >
        <div className="flex items-center justify-between mb-7">
          <div className="flex items-center gap-3">
            <div className="w-8 h-8 rounded-md flex items-center justify-center" style={{ background: 'var(--elevated)', border: '1px solid var(--border)' }}>
              <Terminal size={14} style={{ color: 'var(--text-secondary)' }} />
            </div>
            <h2 className="text-[14px] font-semibold">New incident</h2>
          </div>
          <button onClick={onClose} style={{ color: 'var(--text-muted)' }} className="hover:text-white transition-colors p-1 rounded-lg hover:bg-white/5"><X size={18} /></button>
        </div>
        <form onSubmit={handleSubmit}>
          <label className="text-[11px] font-bold uppercase tracking-widest mb-2 block" style={{ color: 'var(--text-muted)' }}>Incident Title</label>
          <input
            type="text"
            value={title}
            onChange={e => setTitle(e.target.value)}
            placeholder="Payment API returning 500 errors..."
            className="glass-input mb-6"
            autoFocus
          />
          <div className="flex justify-end gap-2.5">
            <button type="button" onClick={onClose} className="btn btn-ghost">Cancel</button>
            <motion.button
              type="submit"
              disabled={!title.trim() || loading}
              className="btn btn-primary"
              whileHover={{ scale: 1.02 }}
              whileTap={{ scale: 0.98 }}
            >
              {loading ? <Loader2 size={14} className="animate-spin" /> : <Zap size={14} />}
              Create
            </motion.button>
          </div>
        </form>
      </motion.div>
    </motion.div>
  );
}

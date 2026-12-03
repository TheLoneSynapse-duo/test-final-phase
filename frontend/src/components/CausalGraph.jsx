import React, { useCallback, useMemo, useState } from 'react';
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  MarkerType,
  MiniMap,
  Position,
  Handle,
} from 'reactflow';
import 'reactflow/dist/style.css';
import { AnimatePresence, motion } from 'framer-motion';
import {
  X, Zap, Lightbulb, Eye, CheckCircle2, AlertTriangle, Database, Terminal,
  ShieldCheck, Clock, GitBranch, Radio, User, ArrowRight,
} from 'lucide-react';

const TONE = {
  action: { color: '#4B5563', border: '#D8DCE3', soft: '#F4F5F7', label: 'Action' },
  success: { color: '#10B981', border: '#A7F3D0', soft: '#ECFDF5', label: 'Successful action' },
  failure: { color: '#EF4444', border: '#FECACA', soft: '#FEF2F2', label: 'Failed action' },
  hypothesis: { color: '#8B5CF6', border: '#DDD6FE', soft: '#F5F3FF', label: 'Hypothesis' },
  observation: { color: '#F59E0B', border: '#FDE68A', soft: '#FFFBEB', label: 'Observation' },
  outcome: { color: '#10B981', border: '#A7F3D0', soft: '#ECFDF5', label: 'Outcome' },
  intervention: { color: '#EF4444', border: '#FECACA', soft: '#FEF2F2', label: 'Intervention' },
  prediction: { color: '#F59E0B', border: '#F59E0B', soft: '#FFFBEB', label: 'Predicted failure' },
};

const ICONS = {
  action: Zap,
  success: CheckCircle2,
  failure: AlertTriangle,
  hypothesis: Lightbulb,
  observation: Eye,
  outcome: CheckCircle2,
  intervention: AlertTriangle,
  prediction: Radio,
};

const NEG = /(fail|failed|still|unable|exhaust|leak|timeout|timed out|degrad|refus|denied|outage|errors| 500|spike)/i;
const POS = /(complete|resolved|nominal|back to|stable|recover|deployed|succeeded|dropped|decreas|restored|fixed|rolling back)/i;

const PLAYBOOK = {
  action: 'kubectl rollout status deploy/<service>',
  success: 'kubectl get events --sort-by=.lastTimestamp | tail -20',
  failure: 'kubectl rollout undo deploy/<service> && kubectl rollout status deploy/<service>',
  hypothesis: 'git log --oneline -n 10 -- <changed-path>',
  observation: 'kubectl logs deploy/<service> --tail=200 | grep -iE "error|timeout|refused"',
  outcome: 'kubectl get pods -o wide',
  intervention: 'kubectl describe pod <pod> | tail -30',
};

const X0 = 48;
const GAP = 254;
const MAIN_Y = 84;
const PRED_Y = 342;
const SIG_Y = 500;

const nodeTypes = { causal: CausalNode };

function toMs(value) {
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? 0 : d.getTime();
}

function clock(value) {
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return '--:--';
  return d.toISOString().slice(11, 19);
}

/**
 * Local memory estimate: how strongly this node matches what we already hold for
 * this incident (same type, same source, extraction confidence). The authoritative
 * pgvector score is only emitted on the backend warning path, so this stays a
 * clearly-labelled on-device approximation.
 */
function memoryScore(evt, allEvents) {
  if (!evt) return 0;
  const t = toMs(evt.timestamp);
  const prior = allEvents.filter((e) => toMs(e.timestamp) < t);
  if (prior.length === 0) return 0;
  const sameType = prior.filter((e) => e.type === evt.type).length / prior.length;
  const sameSource = prior.filter((e) => e.source === evt.source).length / prior.length;
  const confidence = typeof evt.confidence === 'number' ? evt.confidence : 1;
  return Math.min(1, Math.max(0, 0.45 * sameType + 0.25 * sameSource + 0.3 * confidence));
}

function eventTone(evt, index, evts) {
  if (evt.type !== 'action') return TONE[evt.type] ? evt.type : 'action';
  const following = evts.slice(index + 1, index + 3).map((e) => e.content || '').join(' ');
  if (NEG.test(following) && !POS.test(following)) return 'failure';
  if (POS.test(following)) return 'success';
  return 'action';
}

function buildGraph(events, predictions, onSelect) {
  const evts = [...events].sort((a, b) => toMs(a.timestamp) - toMs(b.timestamp));
  const preds = [...predictions].sort((a, b) => toMs(a.created_at) - toMs(b.created_at));
  const nodes = [];
  const edges = [];

  const idOf = (evt, i) => `evt-${evt.id || i}`;

  evts.forEach((evt, i) => {
    const tone = eventTone(evt, i, evts);
    const cfg = TONE[tone] || TONE.action;
    const anchorPrediction = preds.find((p) => toMs(p.created_at) >= toMs(evt.timestamp) && p.suggested_action);
    const score = memoryScore(evt, evts);
    const command = anchorPrediction ? anchorPrediction.suggested_action : PLAYBOOK[tone] || PLAYBOOK.action;

    nodes.push({
      id: idOf(evt, i),
      type: 'causal',
      position: { x: X0 + i * GAP, y: MAIN_Y },
      data: {
        tone,
        kindLabel: cfg.label,
        text: evt.content,
        time: clock(evt.timestamp),
        meta: `${evt.actor || 'unknown'}${evt.source ? ` · ${evt.source}` : ''}`,
        detail: {
          heading: cfg.label,
          tone,
          content: evt.content,
          actor: evt.actor,
          source: evt.source,
          time: clock(evt.timestamp),
          confidence: typeof evt.confidence === 'number' ? evt.confidence : null,
          score,
          scoreNote: `${evts.filter((e) => toMs(e.timestamp) < toMs(evt.timestamp)).length} earlier events in this incident compared on type, source and extraction confidence.`,
          command,
          commandSource: anchorPrediction
            ? 'Cascade prediction suggested action'
            : 'Playbook default — no prediction covered this node',
        },
      },
      sourcePosition: Position.Right,
      targetPosition: Position.Left,
    });

    if (i > 0) {
      edges.push({
        id: `edge-${idOf(evts[i - 1], i - 1)}-${idOf(evt, i)}`,
        source: idOf(evts[i - 1], i - 1),
        target: idOf(evt, i),
        type: 'smoothstep',
        style: { stroke: '#C7CBD3', strokeWidth: 1.5 },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#B6BCC7', width: 14, height: 14 },
      });
    }
  });

  preds.forEach((pred, pIdx) => {
    const anchorIdx = Math.max(
      0,
      evts.reduce((acc, evt, i) => (toMs(evt.timestamp) <= toMs(pred.created_at) ? i : acc), 0),
    );
    const predX = X0 + (anchorIdx + 0.5) * GAP;
    const predId = `pred-${pred.id || pIdx}`;
    const anchorEvt = evts[anchorIdx];
    const score = anchorEvt ? memoryScore(anchorEvt, evts) : 0;
    const chain = Array.isArray(pred.causal_chain) ? pred.causal_chain : [];

    nodes.push({
      id: predId,
      type: 'causal',
      position: { x: predX, y: PRED_Y },
      data: {
        tone: 'prediction',
        kindLabel: pred.outcome ? `Predicted · ${pred.outcome}` : 'Predicted failure',
        text: pred.predicted_failure,
        time: clock(pred.created_at),
        meta: `${Math.round((pred.confidence || 0) * 100)}% · ${pred.time_to_failure_minutes ?? '?'} min out`,
        halo: true,
        topTarget: true,
        leftTarget: false,
        detail: {
          heading: 'Predicted failure',
          tone: 'prediction',
          content: pred.predicted_failure,
          actor: 'DejaVu Ops',
          source: 'agent',
          time: clock(pred.created_at),
          confidence: typeof pred.confidence === 'number' ? pred.confidence : null,
          timeToFailure: pred.time_to_failure_minutes,
          chainLength: chain.length,
          score,
          scoreNote: anchorEvt
            ? `Anchored to the event at ${clock(anchorEvt.timestamp)}; memory match compares that moment against earlier events.`
            : 'No prior event anchored to this prediction.',
          command: pred.suggested_action || PLAYBOOK.failure,
          commandSource: pred.suggested_action
            ? 'Cascade prediction suggested action'
            : 'Playbook default — this prediction shipped without a suggested action',
        },
      },
      sourcePosition: Position.Right,
      targetPosition: Position.Top,
    });

    if (anchorEvt) {
      edges.push({
        id: `edge-anchor-${predId}`,
        source: idOf(anchorEvt, anchorIdx),
        target: predId,
        targetHandle: 'top',
        type: 'smoothstep',
        animated: true,
        style: { stroke: '#F59E0B', strokeWidth: 1.5, strokeDasharray: '5 4' },
        markerEnd: { type: MarkerType.ArrowClosed, color: '#F59E0B', width: 14, height: 14 },
      });
    }

    chain.forEach((signal, sIdx) => {
      const sigId = `${predId}-signal-${sIdx}`;
      const spread = (sIdx - (chain.length - 1) / 2) * 170;
      nodes.push({
        id: sigId,
        type: 'causal',
        variant: 'signal',
        position: { x: Math.max(16, predX + spread), y: SIG_Y },
        data: {
          tone: 'prediction',
          kindLabel: signal.source || 'signal',
          text: signal.signal,
          time: signal.timestamp || '',
          variant: 'signal',
          detail: {
            heading: 'Prediction signal',
            tone: 'prediction',
            content: signal.signal,
            actor: signal.source || 'signal',
            source: signal.source,
            time: signal.timestamp || '—',
            confidence: null,
            score: null,
            scoreNote: 'This is an upstream signal feeding the prediction; it is scored through the prediction above.',
            command: pred.suggested_action || PLAYBOOK.failure,
            commandSource: 'From the prediction this signal feeds',
          },
        },
      });

      edges.push({
        id: `edge-${sigId}`,
        source: sigId,
        target: predId,
        targetHandle: 'top',
        type: 'smoothstep',
        style: { stroke: '#E4B15A', strokeWidth: 1.2, strokeDasharray: '4 4' },
      });
    });
  });

  return { nodes, edges, eventCount: evts.length, predictionCount: preds.length };
}

function CausalNode({ data }) {
  const cfg = TONE[data.tone] || TONE.action;
  const Icon = ICONS[data.tone] || Zap;
  const isSignal = data.variant === 'signal';

  if (isSignal) {
    return (
      <div className="graph-signal-node" style={{ borderColor: cfg.border }}>
        <div className="graph-src">{data.kindLabel}</div>
        <div>{data.text}</div>
        <Handle type="source" position={Position.Bottom} />
      </div>
    );
  }

  return (
    <div
      className="causal-node"
      style={{
        position: 'relative',
        borderColor: cfg.border,
        borderStyle: data.tone === 'prediction' ? 'dashed' : 'solid',
      }}
    >
      <span className="causal-status-bar" style={{ background: cfg.color }} />
      {data.leftTarget !== false && <Handle type="target" position={Position.Left} />}
      <div className="causal-node-head">
        <span className="causal-led" style={{ background: cfg.color }} />
        <span className="node-kind" style={{ color: cfg.color }}>
          {data.kindLabel}
        </span>
        <span className="node-time">{data.time}</span>
      </div>
      <p className="node-text">{data.text}</p>
      {data.meta && (
        <div className="node-meta">
          <Clock size={8} /> {data.meta}
        </div>
      )}
      <Handle type="source" position={Position.Right} />
      {data.topTarget && <Handle type="target" position={Position.Top} id="top" />}
      {data.halo && <div className="blast-halo" />}
    </div>
  );
}

function DetailDrawer({ detail, onClose }) {
  const cfg = TONE[detail.tone] || TONE.action;
  const scorePct = typeof detail.score === 'number' ? Math.round(detail.score * 100) : null;

  return (
    <motion.aside
      initial={{ x: '100%' }}
      animate={{ x: 0 }}
      exit={{ x: '100%' }}
      transition={{ duration: 0.28, ease: [0.16, 1, 0.3, 1] }}
      className="drawer-panel"
      role="dialog"
      aria-label="Node detail"
    >
      <div className="flex items-start justify-between px-5 py-4" style={{ borderBottom: '1px solid var(--border)' }}>
        <div>
          <span
            className="severity-badge"
            style={{ color: cfg.color, background: cfg.soft, borderColor: cfg.border }}
          >
            {detail.heading}
          </span>
          <p className="text-[10px] font-mono mt-2" style={{ color: 'var(--text-muted)' }}>
            {detail.time} · {detail.source || 'unknown'} · {detail.actor || 'unknown'}
          </p>
        </div>
        <button onClick={onClose} className="p-1.5 rounded-lg hover:bg-white/5" style={{ color: 'var(--text-muted)' }} aria-label="Close detail">
          <X size={16} />
        </button>
      </div>

      <div className="flex-1 overflow-y-auto px-5 py-4 space-y-3.5 custom-scrollbar">
        <div className="drawer-section">
          <div className="drawer-label">
            <ShieldCheck size={11} /> Redacted context
          </div>
          <p className="text-[12.5px] leading-relaxed" style={{ color: 'var(--text-primary)' }}>
            {detail.content}
          </p>
          <div className="flex items-center gap-3 mt-3 flex-wrap text-[10px] font-mono" style={{ color: 'var(--text-muted)' }}>
            <span className="flex items-center gap-1"><User size={9} /> {detail.actor || 'unknown'}</span>
            {detail.confidence !== null && detail.confidence !== undefined && (
              <span>{Math.round(detail.confidence * 100)}% extraction confidence</span>
            )}
            {detail.timeToFailure !== null && detail.timeToFailure !== undefined && (
              <span className="flex items-center gap-1"><Clock size={9} /> ~{detail.timeToFailure} min to failure</span>
            )}
          </div>
        </div>

        <div className="drawer-section">
          <div className="drawer-label">
            <Database size={11} /> Memory match · past incidents
          </div>
          {scorePct === null ? (
            <p className="text-[12px]" style={{ color: 'var(--text-muted)' }}>
              Not scored on its own — this signal is evaluated through the prediction it feeds.
            </p>
          ) : (
            <>
              <div className="flex items-baseline justify-between mb-2">
                <span className="text-[19px] font-bold font-mono" style={{ color: cfg.color }}>
                  {scorePct}%
                </span>
                <span className="text-[9.5px] font-mono" style={{ color: 'var(--text-muted)' }}>
                  on-device estimate
                </span>
              </div>
              <div className="memory-bar">
                <span style={{ width: `${scorePct}%` }} />
              </div>
              <p className="text-[10.5px] mt-2.5 leading-relaxed" style={{ color: 'var(--text-muted)' }}>
                {detail.scoreNote}
              </p>
            </>
          )}
        </div>

        <div className="drawer-section">
          <div className="drawer-label">
            <Terminal size={11} /> Recommended next command
          </div>
          <div className="command-block">{detail.command}</div>
          <p className="text-[10px] mt-2" style={{ color: 'var(--text-muted)' }}>
            {detail.commandSource}
          </p>
        </div>

        {detail.chainLength > 0 && (
          <div className="drawer-section">
            <div className="drawer-label">
              <GitBranch size={11} /> Blast radius
            </div>
            <p className="text-[12px]" style={{ color: 'var(--text-secondary)' }}>
              Built from {detail.chainLength} upstream signal{detail.chainLength === 1 ? '' : 's'}, fanned out below the
              moment of prediction.
            </p>
          </div>
        )}
      </div>

      <div className="px-5 py-3 text-[9.5px] font-mono" style={{ borderTop: '1px solid var(--border)', color: 'var(--text-muted)' }}>
        content shown as stored after local redaction
      </div>
    </motion.aside>
  );
}

export default function CausalGraph({ events = [], predictions = [], incident }) {
  const [selected, setSelected] = useState(null);

  const { nodes, edges, eventCount, predictionCount } = useMemo(
    () => buildGraph(events, predictions),
    [events, predictions],
  );

  const onNodeClick = useCallback((_event, node) => {
    if (node?.data?.detail) setSelected(node.data.detail);
  }, []);

  if (events.length === 0) {
    return (
      <div className="max-w-3xl mx-auto text-center py-24">
        <div
          className="w-16 h-16 rounded-2xl flex items-center justify-center mx-auto mb-5"
          style={{ background: 'rgba(34,211,238,0.07)', border: '1px solid rgba(34,211,238,0.15)' }}
        >
          <GitBranch size={28} style={{ color: 'var(--accent-bright)' }} />
        </div>
        <p className="text-[14px] font-medium" style={{ color: 'var(--text-secondary)' }}>
          No causal graph yet
        </p>
        <p className="text-[12px] mt-1.5" style={{ color: 'var(--text-muted)' }}>
          Seed or replay the demo and the timeline will draw itself node by node.
        </p>
      </div>
    );
  }

  return (
    <div className="max-w-[1180px] mx-auto space-y-3">
      <div className="flex items-end justify-between gap-4 flex-wrap">
        <div>
          <h2 className="text-[15px] font-bold font-display flex items-center gap-2">
            <GitBranch size={15} style={{ color: 'var(--accent-bright)' }} />
            Causal Timeline &amp; Blast Radius
          </h2>
          <p className="text-[11px] mt-1" style={{ color: 'var(--text-muted)' }}>
            {eventCount} events · {predictionCount} predictions · {incident?.status === 'resolved' ? 'resolved' : 'live'} —
            click any node for redacted context, memory match and the next command.
          </p>
        </div>
        <div className="graph-legend">
          <span><i style={{ background: '#38BDF8' }} /> action</span>
          <span><i style={{ background: '#34D399' }} /> success / outcome</span>
          <span><i style={{ background: '#F87171' }} /> failed / warning</span>
          <span><i style={{ background: '#A78BFA' }} /> hypothesis</span>
          <span><i style={{ background: '#F59E0B' }} /> predicted failure</span>
        </div>
      </div>

      <div className="graph-shell">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={nodeTypes}
          onNodeClick={onNodeClick}
          onPaneClick={() => setSelected(null)}
          fitView
          fitViewOptions={{ padding: 0.08, maxZoom: 1.1, minZoom: 0.55 }}
          minZoom={0.35}
          maxZoom={1.6}
          nodesConnectable={false}
        >
          <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="#D8DCE3" />
          <Controls showInteractive={false} position="bottom-left" />
          <MiniMap
            pannable
            zoomable={false}
            position="bottom-right"
            maskColor="rgba(244,245,247,0.78)"
            nodeColor={(n) => (TONE[n.data?.tone]?.color || '#94A3B8')}
            style={{ background: '#FFFFFF', border: '1px solid #E2E5EB', borderRadius: 10, width: 130, height: 84 }}
          />
        </ReactFlow>
      </div>

      <AnimatePresence>{selected && <DetailDrawer detail={selected} onClose={() => setSelected(null)} />}</AnimatePresence>
    </div>
  );
}

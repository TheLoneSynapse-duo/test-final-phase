import React from 'react';

const STAGES = [
  { key: 'intake', label: 'Intake', one: 'event', many: 'events' },
  { key: 'privacy', label: 'Redaction', one: 'scan', many: 'scans' },
  { key: 'reasoning', label: 'Gemini', one: 'extract', many: 'extracts' },
  { key: 'memory', label: 'pgvector', one: 'vector', many: 'vectors' },
  { key: 'predictions', label: 'Cascade', one: 'forecast', many: 'forecasts' },
];

export default function PipelineStrip({ events = [], predictions = [] }) {
  const screenEvents = events.filter((e) => e.source === 'screen').length;
  const counts = [events.length, screenEvents, events.length, events.length, predictions.length];

  return (
    <div className="pipeline-strip" role="list" aria-label="Ingestion pipeline">
      {STAGES.map((stage, i) => {
        const count = counts[i];
        const state = stage.key === 'predictions'
          ? (count > 0 ? 'processing' : 'idle')
          : (count > 0 ? 'done' : 'idle');
        return (
          <React.Fragment key={stage.key}>
            <div
              className={`pipeline-module ${state}`}
              role="listitem"
              title={`${stage.label} — ${count} ${count === 1 ? stage.one : stage.many}`}
            >
              <div className="pipeline-module-head">
                <span className="pipeline-led" aria-hidden="true" />
                <span className="pipeline-idx">{String(i + 1).padStart(2, '0')}</span>
              </div>
              <span className="pipeline-name">{stage.label}</span>
              <div className="pipeline-metric">
                {count} {count === 1 ? stage.one : stage.many}
              </div>
            </div>
            {i < STAGES.length - 1 && (
              <span className="pipeline-trace" aria-hidden="true" />
            )}
          </React.Fragment>
        );
      })}
    </div>
  );
}

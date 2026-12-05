import React, { useState, useEffect, useCallback, useRef } from 'react';
import {
  Search, Filter, Download, Upload, BookOpen, Users, Star,
  ChevronDown, ChevronRight, X, Copy, Plus, CheckCircle, AlertCircle,
  Lightbulb, Clock, ExternalLink, FileText, Shield, Trash2
} from 'lucide-react';
import { experienceService } from '../services/api';
import './Experiences.css';
import { LessonReview } from './ExperienceAdvisor';

const roleLabels = {
  frontend_developer: 'Frontend Developer',
  backend_developer: 'Backend Developer',
  devops_sre: 'DevOps / SRE',
  database_engineer: 'Database Engineer',
  qa_test_engineer: 'QA / Test Engineer',
  tech_lead: 'Tech Lead',
};

const levelLabels = {
  beginner: 'Beginner',
  intermediate: 'Intermediate',
  advanced: 'Advanced',
};

const categoryLabels = {
  deployment_configuration: 'Deployment Configuration',
  database_connections: 'Database Connections',
  resource_limits: 'Resource Limits',
  retry_timeout_configuration: 'Retry & Timeout',
  application_compatibility: 'App Compatibility',
  incident_response: 'Incident Response',
  testing_verification: 'Testing & Verification',
};

const categoryDescriptions = {
  deployment_configuration: 'Issues with Kubernetes deployment YAML, manifest structure, or configuration values.',
  database_connections: 'Database connection pool sizing, connection limits, and allocation management.',
  resource_limits: 'CPU, memory, and other resource limits in container orchestration.',
  retry_timeout_configuration: 'Retry policies, timeouts, backoff strategies, and circuit breakers.',
  application_compatibility: 'Version mismatches, API compatibility, and dependency issues.',
  incident_response: 'Response procedures, communication, and coordination during incidents.',
  testing_verification: 'Test environment configuration, verification gaps, and false positives.',
};

const statusColors = {
  verified: 'success',
  reviewed: 'warning',
  unverified: 'default',
};

export default function Experiences({ onOpenRules }) {
  const [experiences, setExperiences] = useState([]);
  const [loading, setLoading] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedRole, setSelectedRole] = useState('');
  const [selectedLevel, setSelectedLevel] = useState('');
  const [selectedCategory, setSelectedCategory] = useState('');
  const [showFilters, setShowFilters] = useState(false);
  const [selectedIds, setSelectedIds] = useState(new Set());
  const [viewingExperience, setViewingExperience] = useState(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [drafting, setDrafting] = useState(false);
  const listRequest = useRef(0);
  const detailRequest = useRef(0);
  const [importing, setImporting] = useState(false);
  const [importPreview, setImportPreview] = useState(null);
  const [importFile, setImportFile] = useState(null);
  const [toast, setToast] = useState(null);
  const [downloading, setDownloading] = useState(false);
  const fileInputRef = useRef(null);

  const fetchExperiences = useCallback(async () => {
    const request = ++listRequest.current;
    setLoading(true);
    try {
      const params = {};
      if (searchQuery) params.search = searchQuery;
      if (selectedRole) params.role = selectedRole;
      if (selectedLevel) params.level = selectedLevel;
      if (selectedCategory) params.category = selectedCategory;
      const data = await experienceService.list(params);
      if (request === listRequest.current) setExperiences(data || []);
    } catch (e) {
      console.error('Failed to fetch experiences:', e);
      if (request === listRequest.current) {
        setExperiences([]);
        setToast({ message: e.response?.data?.detail || 'Failed to load experiences', type: 'error' });
      }
    } finally {
      if (request === listRequest.current) setLoading(false);
    }
  }, [searchQuery, selectedRole, selectedLevel, selectedCategory]);

  useEffect(() => {
    fetchExperiences();
  }, [fetchExperiences]);

  const handleSearch = (e) => {
    e.preventDefault();
    fetchExperiences();
  };

  const toggleSelection = (id) => {
    const newSet = new Set(selectedIds);
    if (newSet.has(id)) {
      newSet.delete(id);
    } else {
      newSet.add(id);
    }
    setSelectedIds(newSet);
  };

  const selectAll = () => {
    setSelectedIds(new Set(experiences.map(e => e.id)));
  };

  const clearSelection = () => {
    setSelectedIds(new Set());
  };

  const handleDownload = async () => {
    if (selectedIds.size === 0) {
      setToast({ message: 'Select experiences to download', type: 'warning' });
      return;
    }
    setDownloading(true);
    try {
      const data = await experienceService.exportSelected(Array.from(selectedIds));
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `experiences-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(url);
      setToast({ message: `Downloaded ${selectedIds.size} experience(s)`, type: 'success' });
    } catch (e) {
      console.error('Download failed:', e);
      setToast({ message: 'Download failed', type: 'error' });
    } finally {
      setDownloading(false);
    }
  };

  const handleImportClick = () => {
    fileInputRef.current?.click();
  };

  const handleFileChange = (e) => {
    const file = e.target.files[0];
    if (!file) return;
    setImportFile(file);
    // Preview the import
    const reader = new FileReader();
    reader.onload = async (event) => {
      try {
        const contents = JSON.parse(event.target.result);
        const experiencesData = Array.isArray(contents) ? contents : contents.experiences || [contents.experience || contents];
        if (!Array.isArray(experiencesData)) throw new Error('Expected an experience or collection');
        const preview = await experienceService.importPreview(experiencesData);
        setImportPreview(preview);
      } catch (err) {
        setToast({ message: 'Invalid JSON file', type: 'error' });
        setImportPreview(null);
      }
    };
    reader.readAsText(file);
    e.target.value = '';
  };

  const handleImportConfirm = async () => {
    if (!importPreview || importPreview.importable_count === 0) {
      setToast({ message: 'No experiences to import', type: 'warning' });
      return;
    }
    setImporting(true);
    try {
      const result = await experienceService.importConfirm({
        experiences: importPreview.experiences.map(e => e.model_dump ? e.model_dump() : e),
        importing_user: 'local-user',
        local_notes: 'Imported from experience library',
      });
      setToast({
        message: `Imported ${result.imported_count} experience(s), ${result.duplicate_count} duplicate(s), ${result.failed_count} failed`,
        type: result.failed_count ? 'error' : result.imported_count > 0 ? 'success' : 'warning',
      });
      setImportPreview(null);
      setImportFile(null);
      setImporting(false);
      fetchExperiences();
    } catch (e) {
      console.error('Import failed:', e);
      setToast({ message: e.response?.data?.detail || 'Import failed', type: 'error' });
      setImporting(false);
    }
  };

  const handleCreateDraftRule = async (experienceId) => {
    if (drafting) return;
    setDrafting(true);
    try {
      const result = await experienceService.draftRule(experienceId, {
        target_service: 'checkout-api',
        target_namespace: 'prod',
      });
      setToast({
        message: `Draft ${result.draft_rule_from_experience.rule_id} v${result.draft_rule_from_experience.rule_version} saved. Add the verified allocation and review it in Rules.`,
        type: 'success',
        action: onOpenRules,
      });
    } catch (e) {
      console.error('Draft rule creation failed:', e);
      setToast({ message: e.response?.data?.detail || 'Failed to create draft rule', type: 'error' });
    } finally {
      setDrafting(false);
    }
  };

  const handleViewExperience = useCallback(async (id) => {
    const request = ++detailRequest.current;
    setDetailLoading(true);
    try {
      const full = await experienceService.get(id);
      if (request === detailRequest.current) setViewingExperience(full);
    } catch (e) {
      if (request === detailRequest.current) setToast({ message: e.response?.data?.detail || 'Could not load experience details', type: 'error' });
    } finally {
      if (request === detailRequest.current) setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('experience');
    if (id) handleViewExperience(id);
    return () => { ++detailRequest.current; ++listRequest.current; };
  }, [handleViewExperience]);

  const handleCopyLink = async (experience) => {
    const url = new URL(window.location.href);
    url.searchParams.set('experience', experience.id);
    try {
      await navigator.clipboard.writeText(url.toString());
      setToast({ message: 'Link copied', type: 'success' });
    } catch {
      setToast({ message: 'Clipboard access unavailable', type: 'error' });
    }
  };

  const toastElement = toast && (
    <div className={`experience-toast ${toast.type}`} role={toast.type === 'error' ? 'alert' : 'status'}>
      {toast.type === 'success' ? <CheckCircle size={14} /> : <AlertCircle size={14} />}
      <span>{toast.message}</span>
      {toast.action && <button onClick={toast.action}>Review draft</button>}
      <button onClick={() => setToast(null)} aria-label="Dismiss notification"><X size={14} /></button>
    </div>
  );

  if (detailLoading) {
    return <div className="experiences-view" role="status">Loading experience details…</div>;
  }

  if (viewingExperience) {
    return (
      <>
        <ExperienceDetail
          experience={viewingExperience}
          onBack={() => {
            ++detailRequest.current;
            setViewingExperience(null);
            const url = new URL(window.location.href);
            url.searchParams.delete('experience');
            window.history.replaceState(null, '', url);
          }}
          onCopyLink={handleCopyLink}
          onCreateDraft={handleCreateDraftRule}
          drafting={drafting}
        />
        {toastElement}
      </>
    );
  }

  return (
    <div className="experiences-view">
      <header className="experiences-header">
        <div className="header-left">
          <BookOpen size={20} className="header-icon" />
          <div>
            <h1 className="header-title">Experience Library</h1>
            <p className="header-subtitle">Learn from shared developer experiences</p>
          </div>
        </div>
        <div className="header-actions">
          <button onClick={handleImportClick} className="btn btn-ghost">
            <Upload size={14} /> Import
          </button>
          <button
            onClick={handleDownload}
            disabled={selectedIds.size === 0 || downloading}
            className="btn btn-primary"
          >
            <Download size={14} />
            {downloading ? 'Exporting...' : `Export (${selectedIds.size})`}
          </button>
        </div>
      </header>

      {/* Search and filters */}
      <div className="search-bar">
        <form onSubmit={handleSearch} className="search-form">
          <Search size={14} className="search-icon" />
          <input
            type="text"
            placeholder="Search experiences by title or summary..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            className="search-input"
          />
          <button type="submit" className="search-btn">Search</button>
        </form>
        <button
          onClick={() => setShowFilters(!showFilters)}
          className={`filter-toggle ${showFilters ? 'active' : ''}`}
        >
          <Filter size={14} /> Filters
          {selectedRole || selectedLevel || selectedCategory ? (
            <span className="filter-badge">Active</span>
          ) : null}
        </button>
      </div>

      {/* Filter panel */}
      {showFilters && (
        <div className="filter-panel">
          <div className="filter-section">
            <label>Developer Role</label>
            <div className="filter-options">
              {Object.entries(roleLabels).map(([value, label]) => (
                <label key={value} className="filter-chip">
                  <input
                    type="checkbox"
                    checked={selectedRole === value}
                    onChange={() => setSelectedRole(selectedRole === value ? '' : value)}
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
          <div className="filter-section">
            <label>Experience Level</label>
            <div className="filter-options">
              {Object.entries(levelLabels).map(([value, label]) => (
                <label key={value} className="filter-chip">
                  <input
                    type="checkbox"
                    checked={selectedLevel === value}
                    onChange={() => setSelectedLevel(selectedLevel === value ? '' : value)}
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
          <div className="filter-section">
            <label>Mistake Category</label>
            <div className="filter-options">
              {Object.entries(categoryLabels).map(([value, label]) => (
                <label key={value} className="filter-chip">
                  <input
                    type="checkbox"
                    checked={selectedCategory === value}
                    onChange={() => setSelectedCategory(selectedCategory === value ? '' : value)}
                  />
                  {label}
                </label>
              ))}
            </div>
          </div>
          {(selectedRole || selectedLevel || selectedCategory) && (
            <button onClick={() => { setSelectedRole(''); setSelectedLevel(''); setSelectedCategory(''); }} className="clear-filters">
              Clear filters
            </button>
          )}
        </div>
      )}

      {/* Import preview modal */}
      {importPreview && (
        <ImportPreviewModal
          preview={importPreview}
          onClose={() => { setImportPreview(null); setImportFile(null); }}
          onConfirm={handleImportConfirm}
          importing={importing}
        />
      )}

      {/* Hidden file input */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".json"
        onChange={handleFileChange}
        className="hidden"
      />

      {/* Experience list */}
      <div className="experiences-grid">
        {loading ? (
          <div className="loading-state">
            <div className="loading-spinner" />
            <p>Loading experiences...</p>
          </div>
        ) : experiences.length === 0 ? (
          <div className="empty-state">
            <BookOpen size={32} className="empty-icon" />
            <h3>No experiences found</h3>
            <p>
              {searchQuery || selectedRole || selectedLevel || selectedCategory
                ? 'Try adjusting your search or filters'
                : 'The experience library is empty. Import experiences to get started.'}
            </p>
          </div>
        ) : (
          experiences.map((exp) => (
            <ExperienceCard
              key={exp.id}
              experience={exp}
              selected={selectedIds.has(exp.id)}
              onSelect={() => toggleSelection(exp.id)}
              onView={() => handleViewExperience(exp.id)}
              onCopyLink={handleCopyLink}
            />
          ))
        )}
      </div>

      {/* Selection bar */}
      {selectedIds.size > 0 && (
        <div className="selection-bar">
          <span>{selectedIds.size} selected</span>
          <button onClick={selectAll} className="selection-btn">Select all</button>
          <button onClick={clearSelection} className="selection-btn">Clear</button>
          <button onClick={handleDownload} disabled={downloading} className="selection-btn primary">
            <Download size={12} /> Export selected
          </button>
        </div>
      )}

      {toastElement}
    </div>
  );
}

function ExperienceCard({ experience, selected, onSelect, onView, onCopyLink }) {
  const roleBadges = experience.relevant_roles?.slice(0, 2).map(r => roleLabels[r] || r);
  const remainingRoles = experience.relevant_roles?.length > 2 ? experience.relevant_roles.length - 2 : 0;

  return (
    <div className={`experience-card ${selected ? 'selected' : ''}`} onClick={onView}
      role="button" tabIndex={0} aria-label={`Read ${experience.title}`}
      onKeyDown={e => {
        if (e.target === e.currentTarget && ['Enter', ' '].includes(e.key)) {
          e.preventDefault(); onView();
        }
      }}>
      <div className="card-checkbox">
        <input
          type="checkbox"
          checked={selected}
          aria-label={`Select ${experience.title}`}
          onChange={onSelect}
          onClick={(e) => e.stopPropagation()}
        />
      </div>
      <div className="card-header">
        <span className={`status-badge status-${experience.verification_status || 'unverified'}`}>
          {experience.verification_status === 'verified' ? 'Verified' :
           experience.verification_status === 'reviewed' ? 'Reviewed' : 'Unverified'}
        </span>
        <span className="source-type">{experience.source_type}</span>
      </div>
      <h3 className="card-title">{experience.title}</h3>
      <p className="card-summary">{experience.summary}</p>
      <div className="card-tags">
        {roleBadges.map(r => (
          <span key={r} className="tag role-tag">
            <Users size={10} /> {r}
          </span>
        ))}
        {remainingRoles > 0 && (
          <span className="tag extra-tag">+{remainingRoles} more</span>
        )}
        <span className="tag level-tag">{levelLabels[experience.experience_level] || experience.experience_level}</span>
        <span className="tag category-tag">{categoryLabels[experience.mistake_category] || experience.mistake_category}</span>
      </div>
      {experience.technology_tags?.length > 0 && (
        <div className="card-tech">
          {experience.technology_tags.slice(0, 3).map(t => (
            <span key={t} className="tech-tag">{t}</span>
          ))}
        </div>
      )}
      <div className="card-footer">
        <button onClick={(e) => { e.stopPropagation(); onCopyLink(experience); }} className="card-btn">
          <Copy size={12} /> Link
        </button>
        {experience.published_at && (
          <span className="card-date">
            <Clock size={10} /> {new Date(experience.published_at).toLocaleDateString()}
          </span>
        )}
      </div>
    </div>
  );
}

function ExperienceDetail({ experience, onBack, onCopyLink, onCreateDraft, drafting }) {
  const roleBadges = experience.relevant_roles?.map(r => roleLabels[r] || r);
  const lessonList = experience.lessons || [];
  const checklist = experience.prevention_checklist || [];

  return (
    <div className="experience-detail">
      <header className="detail-header">
        <button onClick={onBack} className="back-btn">
          <ChevronRight size={16} style={{ transform: 'rotate(180deg)' }} /> Back
        </button>
        <div className="detail-header-info">
          <span className={`status-badge status-${experience.verification_status || 'unverified'}`}>
            {experience.verification_status === 'verified' ? 'Verified' :
             experience.verification_status === 'reviewed' ? 'Reviewed' : 'Unverified'}
          </span>
          <span className="source-type">{experience.source_type}</span>
          {experience.source?.author && (
            <span className="author-tag">By {experience.source.author}</span>
          )}
        </div>
      </header>

      <div className="detail-content">
        <div className="detail-main">
          <h1 className="detail-title">{experience.title}</h1>
          <p className="detail-summary">{experience.summary}</p>

          <div className="detail-section">
            <h2 className="section-title">
              <Lightbulb size={14} /> What Happened
            </h2>
            <div className="detail-symptoms">
              {experience.symptoms?.map((symptom, i) => (
                <div key={i} className="symptom-item">
                  <AlertCircle size={12} /> {symptom}
                </div>
              ))}
            </div>
            {experience.impact && (
              <div className="impact-box">
                <strong>Impact:</strong> {experience.impact}
              </div>
            )}
          </div>

          <div className="detail-section">
            <h2 className="section-title">
              <FileText size={14} /> Evidence & Root Cause
            </h2>
            {experience.evidence && (
              <div className="evidence-box">
                <p>{experience.evidence}</p>
              </div>
            )}
            <div className="confidence-meter">
              <span>Root cause confidence:</span>
              <div className="confidence-bar">
                <div
                  className="confidence-fill"
                  style={{ width: `${(experience.root_cause_confidence || 0.5) * 100}%` }}
                />
              </div>
              <span>{Math.round((experience.root_cause_confidence || 0.5) * 100)}%</span>
            </div>
          </div>

          <div className="detail-section">
            <h2 className="section-title">
              <Shield size={14} /> What Was Tried
            </h2>
            <div className="actions-list">
              {experience.actions_attempted?.map((action, i) => (
                <div key={i} className="action-item">
                  <CheckCircle size={12} /> {action}
                </div>
              ))}
            </div>
          </div>

          <div className="detail-section">
            <h2 className="section-title">
              <CheckCircle size={14} /> Outcomes
            </h2>
            <div className="outcomes-list">
              {experience.outcomes?.map((outcome, i) => (
                <div key={i} className="outcome-item">
                  <CheckCircle size={12} style={{ color: 'var(--success)' }} /> {outcome}
                </div>
              ))}
            </div>
          </div>

          {experience.resolution && (
            <div className="detail-section">
              <h2 className="section-title">
                <CheckCircle size={14} /> Resolution
              </h2>
              <div className="resolution-box">
                <p>{experience.resolution}</p>
              </div>
            </div>
          )}

          <div className="detail-section">
            <h2 className="section-title">
              <Lightbulb size={14} /> Lessons Learned
            </h2>
            <div className="lessons-list">
              {lessonList.map((lesson, i) => (
                <div key={i} className="lesson-item">
                  <Star size={12} /> {lesson}
                </div>
              ))}
            </div>
          </div>

          {checklist.length > 0 && (
            <div className="detail-section">
              <h2 className="section-title">
                <Shield size={14} /> Prevention Checklist
              </h2>
              <div className="checklist">
                {checklist.map((item, i) => (
                  <label key={i} className="checklist-item">
                    <input type="checkbox" /> {item}
                  </label>
                ))}
              </div>
            </div>
          )}

          {experience.contributing_action && (
            <div className="detail-section">
              <h2 className="section-title">
                <AlertCircle size={14} /> Contributing Action
              </h2>
              <p>{experience.contributing_action}</p>
              {experience.contributing_configuration && (
                <div className="config-block">
                  <strong>Configuration:</strong>
                  <pre>{experience.contributing_configuration}</pre>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="detail-sidebar">
          <LessonReview experienceId={experience.id} />
          <div className="sidebar-section">
            <h3>Metadata</h3>
            <dl className="metadata-list">
              <dt>Experience ID</dt>
              <dd><code onClick={() => onCopyLink(experience)} className="copyable">{experience.id}</code></dd>
              <dt>Schema Version</dt>
              <dd>{experience.schema_version}</dd>
              <dt>Category</dt>
              <dd>{categoryLabels[experience.mistake_category] || experience.mistake_category}</dd>
              <dt>Level</dt>
              <dd>{levelLabels[experience.experience_level] || experience.experience_level}</dd>
              <dt>Incident Date</dt>
              <dd>{experience.incident_date ? new Date(experience.incident_date).toLocaleDateString() : 'Unknown'}</dd>
              <dt>Published</dt>
              <dd>{experience.published_at ? new Date(experience.published_at).toLocaleDateString() : 'Unknown'}</dd>
            </dl>
          </div>

          <div className="sidebar-section">
            <h3>Relevant Roles</h3>
            <div className="role-list">
              {roleBadges.map(role => (
                <span key={role} className="role-badge">
                  <Users size={10} /> {role}
                </span>
              ))}
            </div>
          </div>

          {experience.technology_tags?.length > 0 && (
            <div className="sidebar-section">
              <h3>Technology Tags</h3>
              <div className="tech-list">
                {experience.technology_tags.map(t => (
                  <span key={t} className="tech-chip">{t}</span>
                ))}
              </div>
            </div>
          )}

          {experience.service_tags?.length > 0 && (
            <div className="sidebar-section">
              <h3>Service Tags</h3>
              <div className="tech-list">
                {experience.service_tags.map(t => (
                  <span key={t} className="tech-chip">{t}</span>
                ))}
              </div>
            </div>
          )}

          {/^https?:\/\//i.test(experience.source?.original_url || '') && (
            <div className="sidebar-section">
              <h3>Source</h3>
              <a
                href={experience.source.original_url}
                target="_blank"
                rel="noopener noreferrer"
                className="source-link"
              >
                <ExternalLink size={12} />
                {experience.source.original_url}
              </a>
              {experience.source?.reference && (
                <p className="source-ref">Reference: {experience.source.reference}</p>
              )}
            </div>
          )}

          <div className="sidebar-actions">
            <button onClick={() => onCopyLink(experience)} className="sidebar-btn">
              <Copy size={12} /> Copy Link
            </button>
            {experience.mistake_category === 'database_connections' &&
             experience.relevant_roles?.some(r => ['backend_developer', 'database_engineer'].includes(r)) && (
              <button onClick={() => onCreateDraft(experience.id)} disabled={drafting} className="sidebar-btn primary">
                <Shield size={12} /> {drafting ? 'Saving draft…' : 'Create Draft Rule'}
              </button>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

function ImportPreviewModal({ preview, onClose, onConfirm, importing }) {
  return (
    <div className="experience-import-modal modal-overlay" onClick={importing ? undefined : onClose} role="dialog" aria-modal="true" aria-label="Import Preview">
      <div className="modal-content" onClick={e => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Import Preview</h2>
          <button onClick={onClose} className="modal-close"><X size={16} /></button>
        </div>
        <div className="modal-body">
          <div className="preview-summary">
            <p>
              <strong>{preview.total_count}</strong> experiences found,
              <strong> {preview.importable_count}</strong> importable,
              <strong> {preview.duplicates.length}</strong> duplicates,
              <strong> {preview.validation_errors.length}</strong> errors
            </p>
          </div>

          {preview.validation_errors.length > 0 && (
            <div className="preview-section errors">
              <h3>Validation Errors</h3>
              <ul>
                {preview.validation_errors.map((err, i) => (
                  <li key={i}>{err}</li>
                ))}
              </ul>
            </div>
          )}

          {preview.duplicates.length > 0 && (
            <div className="preview-section duplicates">
              <h3>Duplicates (will be skipped)</h3>
              <ul>
                {preview.duplicates.map((dup, i) => (
                  <li key={i}>
                    <AlertCircle size={12} />
                    {dup.imported_title} — {dup.message}
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="preview-section experiences">
            <h3>Experiences to Import</h3>
            <div className="preview-list">
              {preview.experiences.map((exp, i) => (
                <div key={i} className="preview-item">
                  <div className="preview-item-header">
                    <strong>{exp.title}</strong>
                    <span className="preview-item-meta">
                      {exp.source?.author || 'Unknown author'}
                      {exp.source?.original_url ? (
                        <a href={exp.source.original_url} target="_blank" rel="noopener" className="preview-link">
                          <ExternalLink size={10} /> Source
                        </a>
                      ) : null}
                    </span>
                  </div>
                  <p className="preview-item-summary">{exp.summary}</p>
                  <div className="preview-tags">
                    {exp.relevant_roles?.map(r => (
                      <span key={r} className="preview-tag">{roleLabels[r] || r}</span>
                    ))}
                    <span className="preview-tag">{levelLabels[exp.experience_level]}</span>
                    <span className="preview-tag">{categoryLabels[exp.mistake_category]}</span>
                  </div>
                  {preview.missing_information?.find(m => m.title === exp.title)?.missing?.map(m => (
                    <div key={m.field} className="preview-missing">
                      <AlertCircle size={10} />
                      {m.field}: {m.note}
                    </div>
                  ))}
                </div>
              ))}
            </div>
          </div>

          {preview.sanitization_applied.length > 0 && (
            <div className="preview-section sanitization">
              <h3>Sanitization Applied</h3>
              <ul>
                {preview.sanitization_applied.map((note, i) => (
                  <li key={i}>{note}</li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <div className="modal-footer">
          <button onClick={onClose} className="btn btn-ghost">Cancel</button>
          <button
            onClick={onConfirm}
            disabled={importing || preview.importable_count === 0}
            className="btn btn-primary"
          >
            {importing ? 'Importing...' : `Confirm Import (${preview.importable_count} experiences)`}
          </button>
        </div>
      </div>
    </div>
  );
}

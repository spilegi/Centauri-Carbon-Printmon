import { useEffect, useState } from 'react';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { FormField } from '../components/FormField';
import { Skeleton } from '../components/Skeleton';
import { categoryLabel } from '../categories';
import { fmtDateTime, fmtPct01, fmtRelative } from '../format';
import { useLive } from '../live';
import { useToast } from '../toast';
import type { Failure } from '../types';

const PAGE_LIMIT = 100;

export function FailuresPage() {
  const { printers } = useLive();
  const [failures, setFailures] = useState<Failure[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [printerId, setPrinterId] = useState('');

  useEffect(() => {
    let cancelled = false;
    setFailures(null);
    api
      .listFailures({ printerId: printerId || undefined, limit: PAGE_LIMIT })
      .then((list) => {
        if (!cancelled) {
          setFailures(list);
          setError(null);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          setError(e instanceof ApiError ? e.message : 'Failed to load failures');
          setFailures([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [printerId]);

  const printerName = (id: string) => printers.find((p) => p.id === id)?.name ?? id;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Failure history</h1>
        <FormField label="Printer" htmlFor="fail-printer">
          <select
            id="fail-printer"
            value={printerId}
            onChange={(e) => setPrinterId(e.target.value)}
            title="Filter by printer"
            style={{ minWidth: 180 }}
          >
            <option value="">All printers</option>
            {printers.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </FormField>
      </div>

      {error && <div className="form-error">{error}</div>}
      {!failures ? (
        <>
          <Skeleton style={{ height: 120, marginBottom: 12 }} />
          <Skeleton style={{ height: 120 }} />
        </>
      ) : failures.length === 0 ? (
        <EmptyState
          title="No failures recorded"
          hint="When monitoring detects a problem (spaghetti, detachment, clog, …) it will be logged here with evidence."
        />
      ) : (
        <div className="failure-list">
          {failures.map((f) => (
            <FailureCard key={f.id} failure={f} printerName={printerName(f.printerId)} onUpdated={(updated) => {
              setFailures((prev) => prev?.map((x) => (x.id === updated.id ? updated : x)) ?? null);
            }} />
          ))}
        </div>
      )}
    </div>
  );
}

function FailureCard({
  failure,
  printerName,
  onUpdated,
}: {
  failure: Failure;
  printerName: string;
  onUpdated: (f: Failure) => void;
}) {
  const toast = useToast();
  const [note, setNote] = useState(failure.feedback.note ?? '');
  const [showNote, setShowNote] = useState(false);
  const [busy, setBusy] = useState<'accurate' | 'inaccurate' | null>(null);
  const f = failure;

  const sendFeedback = async (accurate: boolean) => {
    setBusy(accurate ? 'accurate' : 'inaccurate');
    try {
      await api.failureFeedback(f.id, { accurate, ...(note.trim() ? { note: note.trim() } : {}) });
      onUpdated({
        ...f,
        feedback: { accurate, note: note.trim() || null },
      });
      toast.push('success', accurate ? 'Marked as accurate — thanks!' : 'Marked as not accurate — thanks!');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to send feedback');
    } finally {
      setBusy(null);
    }
  };

  return (
    <Card className="failure-card">
      <div className="failure-head">
        <div className="failure-head-main">
          <Badge tone={f.resolvedAt == null ? 'err' : 'muted'} title={f.resolvedAt == null ? 'Not resolved yet' : undefined}>
            {categoryLabel(f.category)}
          </Badge>
          <span className="failure-where">{printerName}</span>
          <Badge tone={f.mode === 'auto_pause' ? 'info' : 'muted'} title={`Detection mode: ${f.mode}`}>
            {f.mode}
          </Badge>
          <Badge tone="muted" title="Detection confidence">
            {fmtPct01(f.confidence)}
          </Badge>
          {f.feedback.accurate != null && (
            <Badge tone={f.feedback.accurate ? 'ok' : 'warn'} title="Your feedback">
              {f.feedback.accurate ? 'marked accurate' : 'marked inaccurate'}
            </Badge>
          )}
        </div>
        <span className="small muted" title={fmtDateTime(f.detectedAt)}>
          {fmtRelative(f.detectedAt)}
          {f.resolvedAt != null ? ` — resolved ${fmtRelative(f.resolvedAt)}` : ''}
        </span>
      </div>

      <p className="failure-explanation">{f.explanation}</p>

      {f.action && (
        <div className="chip-row">
          <Badge tone={f.action.taken ? 'info' : 'muted'} title="Action taken by PrintGuard">
            {f.action.taken ? `Action: ${f.action.reason || 'taken'}` : 'No action taken'}
          </Badge>
          {f.action.taken && f.action.verified != null && (
            <Badge tone={f.action.verified ? 'ok' : 'warn'} title="Telemetry verification of the action">
              {f.action.verified ? 'verified' : 'not verified'}
            </Badge>
          )}
        </div>
      )}

      {(f.evidence.images.length > 0 || f.evidence.video) && (
        <div className="evidence">
          {f.evidence.images.length > 0 && (
            <div className="evidence-images">
              {f.evidence.images.map((img, i) => (
                <a
                  key={i}
                  href={api.mediaUrl(f.printerId, img)}
                  target="_blank"
                  rel="noreferrer"
                  title="Open full size"
                >
                  <img src={api.mediaUrl(f.printerId, img)} alt={`Evidence ${i + 1}`} loading="lazy" />
                </a>
              ))}
            </div>
          )}
          {f.evidence.video && (
            <video className="evidence-video" controls src={api.mediaUrl(f.printerId, f.evidence.video)} title="Failure video" preload="metadata" />
          )}
        </div>
      )}

      <div className="feedback-row">
        <span className="small muted">Was this detection accurate?</span>
        <Button
          size="sm"
          variant={f.feedback.accurate === true ? 'primary' : 'secondary'}
          loading={busy === 'accurate'}
          onClick={() => void sendFeedback(true)}
          title="Mark this detection as accurate"
        >
          👍 Accurate
        </Button>
        <Button
          size="sm"
          variant={f.feedback.accurate === false ? 'primary' : 'secondary'}
          loading={busy === 'inaccurate'}
          onClick={() => void sendFeedback(false)}
          title="Mark this detection as not accurate"
        >
          👎 Not accurate
        </Button>
        {!showNote ? (
          <Button size="sm" variant="ghost" onClick={() => setShowNote(true)} title="Add a note with your feedback">
            Add note
          </Button>
        ) : (
          <FormField label="Note" htmlFor={`fb-note-${f.id}`}>
            <div className="note-row">
              <input
                id={`fb-note-${f.id}`}
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder="Optional note (sent with next feedback click)"
              />
              <Button size="sm" variant="ghost" onClick={() => setShowNote(false)} title="Hide note">
                Hide
              </Button>
            </div>
          </FormField>
        )}
      </div>
      {f.feedback.note && <div className="small muted">Note: {f.feedback.note}</div>}
    </Card>
  );
}

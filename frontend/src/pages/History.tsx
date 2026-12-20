import { useEffect, useMemo, useState } from 'react';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { FormField } from '../components/FormField';
import { Skeleton } from '../components/Skeleton';
import { Table } from '../components/Table';
import { fmtDateTime, fmtDuration } from '../format';
import type { Tone } from '../health';
import { useLive } from '../live';
import type { Job } from '../types';

const STATUS_TONE: Record<Job['status'], Tone> = {
  running: 'info',
  completed: 'ok',
  failed: 'err',
  cancelled: 'warn',
  interrupted: 'warn',
};

const PAGE_LIMIT = 200;

export function HistoryPage() {
  const { printers } = useLive();
  const [jobs, setJobs] = useState<Job[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [printerId, setPrinterId] = useState('');
  const [status, setStatus] = useState('');
  const [expanded, setExpanded] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    setJobs(null);
    api
      .listJobs({ printerId: printerId || undefined, status: status || undefined, limit: PAGE_LIMIT })
      .then((list) => {
        if (!cancelled) {
          setJobs(list);
          setError(null);
        }
      })
      .catch((e) => {
        if (!cancelled) {
          setError(e instanceof ApiError ? e.message : 'Failed to load jobs');
          setJobs([]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [printerId, status]);

  const printerName = useMemo(() => {
    const map = new Map(printers.map((p) => [p.id, p.name]));
    return (id: string) => map.get(id) ?? id;
  }, [printers]);

  return (
    <div className="page">
      <div className="page-header">
        <h1>Print history</h1>
      </div>

      <Card>
        <div className="filter-row">
          <FormField label="Printer" htmlFor="hist-printer">
            <select id="hist-printer" value={printerId} onChange={(e) => setPrinterId(e.target.value)} title="Filter by printer">
              <option value="">All printers</option>
              {printers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Status" htmlFor="hist-status">
            <select id="hist-status" value={status} onChange={(e) => setStatus(e.target.value)} title="Filter by status">
              <option value="">All statuses</option>
              <option value="running">Running</option>
              <option value="completed">Completed</option>
              <option value="failed">Failed</option>
              <option value="cancelled">Cancelled</option>
              <option value="interrupted">Interrupted</option>
            </select>
          </FormField>
        </div>

        {error && <div className="form-error">{error}</div>}
        {!jobs ? (
          <Skeleton style={{ height: 200 }} />
        ) : jobs.length === 0 ? (
          <EmptyState
            title="No print jobs recorded"
            hint="Jobs appear here as prints start and finish. History is stored locally by PrintGuard."
          />
        ) : (
          <Table>
            <thead>
              <tr>
                <th>Printer</th>
                <th>File</th>
                <th>Status</th>
                <th>Started</th>
                <th>Duration</th>
                <th>Layers</th>
                <th>Filament</th>
                <th>Timelapse</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map((j) => (
                <JobRow
                  key={j.id}
                  job={j}
                  printerName={printerName(j.printerId)}
                  expanded={expanded === j.id}
                  onToggle={() => setExpanded(expanded === j.id ? null : j.id)}
                />
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}

function JobRow({
  job,
  printerName,
  expanded,
  onToggle,
}: {
  job: Job;
  printerName: string;
  expanded: boolean;
  onToggle: () => void;
}) {
  return (
    <>
      <tr className="clickable-row" onClick={onToggle} title={expanded ? 'Collapse details' : 'Show details'}>
        <td>{printerName}</td>
        <td className="break-all" title={job.filename ?? undefined}>
          {job.filename ?? '—'}
        </td>
        <td>
          <Badge tone={STATUS_TONE[job.status]}>{job.status}</Badge>
        </td>
        <td>{fmtDateTime(job.startedAt)}</td>
        <td>{fmtDuration(job.durationS)}</td>
        <td>{job.layers ?? '—'}</td>
        <td>
          {job.filamentEstimateM != null ? (
            <span title={job.filamentMeasured ? 'Measured from printer telemetry' : 'Estimated from gcode'}>
              {job.filamentEstimateM.toFixed(1)} m{' '}
              <Badge tone={job.filamentMeasured ? 'ok' : 'muted'}>{job.filamentMeasured ? 'measured' : 'est'}</Badge>
            </span>
          ) : (
            '—'
          )}
        </td>
        <td>
          {job.timelapseUrl ? (
            <a
              href={job.timelapseUrl}
              target="_blank"
              rel="noreferrer"
              className="btn btn-ghost btn-sm"
              title="Open timelapse"
              onClick={(e) => e.stopPropagation()}
            >
              ▶ play
            </a>
          ) : (
            <span className="muted">—</span>
          )}
        </td>
      </tr>
      {expanded && (
        <tr className="detail-row">
          <td colSpan={8}>
            <div className="job-detail">
              <div className="small">
                <strong>Job ID:</strong> {job.id}
                {job.taskId && (
                  <>
                    {' '}
                    <strong>Task:</strong> {job.taskId}
                  </>
                )}
                {job.endedAt != null && (
                  <>
                    {' '}
                    <strong>Ended:</strong> {fmtDateTime(job.endedAt)}
                  </>
                )}
              </div>
              {job.timelapseUrl && (
                <video className="timelapse-video" controls src={job.timelapseUrl} title="Timelapse playback" preload="metadata" />
              )}
              {Object.keys(job.meta ?? {}).length > 0 && (
                <details>
                  <summary className="small">Metadata</summary>
                  <pre className="json-pre small">{JSON.stringify(job.meta, null, 2)}</pre>
                </details>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

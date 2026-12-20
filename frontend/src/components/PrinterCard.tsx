import { Link } from 'react-router-dom';
import type { PrinterInfo, PrinterStatus } from '../types';
import { Badge } from './Badge';
import { LiveSnapshot } from './LiveSnapshot';
import { ProgressBar } from './ProgressBar';
import { Skeleton } from './Skeleton';
import { categoryLabel } from '../categories';
import { etaString, fmtDuration, fmtProgress, fmtTemp } from '../format';
import { connectionTone, machineStateTone, monitoringTone, printHealth } from '../health';

export function PrinterCard({ printer, status }: { printer: PrinterInfo; status?: PrinterStatus }) {
  const health = printHealth(status);
  const printing = status?.print.state === 'printing' || status?.print.state === 'pausing';

  return (
    <Link to={`/printer/${printer.id}`} className="printer-card card" title={`Open ${printer.name}`}>
      <div className="card-body printer-card-body">
        <div className="printer-card-head">
          <span className="printer-name">{printer.name}</span>
          <span className="head-badges">
            {status && (
              <Badge tone={connectionTone(status)} title={status.connected ? 'SDCP connected' : 'SDCP disconnected'}>
                {status.connected ? 'Connected' : 'Offline'}
              </Badge>
            )}
            {status && <Badge tone={machineStateTone(status.machineState)}>{status.machineState}</Badge>}
          </span>
        </div>

        <LiveSnapshot printerId={printer.id} alt={`${printer.name} camera preview`} className="printer-card-snapshot" />

        {!status ? (
          <div className="printer-card-waiting">
            <Skeleton style={{ height: 12, width: '60%', marginBottom: 8 }} />
            <Skeleton style={{ height: 12, width: '40%' }} />
            <div className="muted small">Waiting for telemetry…</div>
          </div>
        ) : (
          <>
            <div className="printer-card-job">
              {printing || status.print.state === 'paused' ? (
                <>
                  <div className="job-filename" title={status.print.filename ?? undefined}>
                    {status.print.filename ?? 'Unknown file'}
                  </div>
                  <ProgressBar
                    value={status.print.progressPct}
                    tone={status.print.state === 'paused' ? 'warn' : 'ok'}
                    label="Print progress"
                  />
                  <div className="job-meta small muted">
                    <span>{fmtProgress(status.print.progressPct)}</span>
                    <span>
                      Layer {status.print.currentLayer ?? '—'}
                      {status.print.totalLayers ? `/${status.print.totalLayers}` : ''}
                    </span>
                    <span title="Estimated time remaining">ETA {etaString(status.print.elapsedS, status.print.totalSEstimate)}</span>
                    <span title="Elapsed time">{fmtDuration(status.print.elapsedS)}</span>
                  </div>
                </>
              ) : (
                <div className="small muted">
                  {status.print.state === 'complete'
                    ? 'Last print complete'
                    : status.print.state === 'error'
                      ? status.print.errorReason ?? 'Print error'
                      : `No print running (${status.print.state})`}
                </div>
              )}
            </div>

            <div className="printer-card-temps small">
              <span title="Nozzle temperature">🌡 {fmtTemp(status.temps.nozzle, status.temps.nozzleTarget)}</span>
              <span title="Bed temperature">🛏 {fmtTemp(status.temps.bed, status.temps.bedTarget)}</span>
              {status.temps.chamber != null && <span title="Chamber temperature">♨ {fmtTemp(status.temps.chamber)}</span>}
            </div>

            <div className="printer-card-chips">
              <Badge tone={health.tone} title="Print health">
                {health.label}
              </Badge>
              <Badge tone={monitoringTone(status.monitoring.state)} title="Monitoring state">
                {status.monitoring.state}
              </Badge>
              {status.monitoring.activeFailure && (
                <Badge tone="err" title="Active failure">
                  {categoryLabel(status.monitoring.activeFailure)}
                </Badge>
              )}
              {status.degraded.map((d) => (
                <Badge key={d} tone="warn" title={`Degraded: ${d}`}>
                  {d}
                </Badge>
              ))}
              {status.print.state === 'error' && (
                <Badge tone="err" title={status.print.errorReason ?? undefined}>
                  print error #{status.print.errorNumber ?? '?'}
                </Badge>
              )}
            </div>
          </>
        )}
      </div>
    </Link>
  );
}

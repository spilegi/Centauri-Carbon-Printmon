import { Badge } from '../../components/Badge';
import { Card } from '../../components/Card';
import { ProgressBar } from '../../components/ProgressBar';
import { etaString, fmtDuration, fmtProgress, fmtTemp } from '../../format';
import type { PrinterStatus } from '../../types';

function TempRow({ label, value, target }: { label: string; value: number | null; target: number | null }) {
  const heating = target != null && target > 0 && value != null && value < target - 2;
  return (
    <div className="telemetry-row">
      <span className="telemetry-label">{label}</span>
      <span className={`telemetry-value${heating ? ' text-warn' : ''}`}>{fmtTemp(value, target)}</span>
    </div>
  );
}

export function TelemetryPanel({ status }: { status: PrinterStatus }) {
  const p = status.print;
  const pos = status.position;
  return (
    <Card title="Telemetry">
      <div className="telemetry-grid">
        <div>
          <h3 className="panel-subhead">Temperatures</h3>
          <TempRow label="Nozzle" value={status.temps.nozzle} target={status.temps.nozzleTarget} />
          <TempRow label="Bed" value={status.temps.bed} target={status.temps.bedTarget} />
          <TempRow label="Chamber" value={status.temps.chamber} target={status.temps.chamberTarget} />
          <h3 className="panel-subhead">Fans</h3>
          <div className="telemetry-row">
            <span className="telemetry-label">Part</span>
            <span className="telemetry-value">{status.fans.part != null ? `${Math.round(status.fans.part * 100)}%` : '—'}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Aux</span>
            <span className="telemetry-value">{status.fans.aux != null ? `${Math.round(status.fans.aux * 100)}%` : '—'}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Chamber</span>
            <span className="telemetry-value">{status.fans.chamber != null ? `${Math.round(status.fans.chamber * 100)}%` : '—'}</span>
          </div>
        </div>
        <div>
          <h3 className="panel-subhead">Print</h3>
          <div className="telemetry-row">
            <span className="telemetry-label">State</span>
            <span className="telemetry-value">{p.state}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Progress</span>
            <span className="telemetry-value">{fmtProgress(p.progressPct)}</span>
          </div>
          <ProgressBar value={p.progressPct} tone={p.state === 'paused' ? 'warn' : 'ok'} label="Print progress" />
          <div className="telemetry-row">
            <span className="telemetry-label">Layer</span>
            <span className="telemetry-value">
              {p.currentLayer ?? '—'}
              {p.totalLayers ? ` / ${p.totalLayers}` : ''}
            </span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Elapsed</span>
            <span className="telemetry-value">{fmtDuration(p.elapsedS)}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">ETA</span>
            <span className="telemetry-value">{etaString(p.elapsedS, p.totalSEstimate)}</span>
          </div>
          <h3 className="panel-subhead">Motion</h3>
          <div className="telemetry-row">
            <span className="telemetry-label">Speed</span>
            <span className="telemetry-value">{status.speedPct != null ? `${Math.round(status.speedPct)}%` : '—'}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Position</span>
            <span className="telemetry-value">
              X{pos.x ?? '—'} Y{pos.y ?? '—'} Z{pos.z ?? '—'}
            </span>
          </div>
          {status.firmware && (
            <div className="telemetry-row">
              <span className="telemetry-label">Firmware</span>
              <span className="telemetry-value">{status.firmware}</span>
            </div>
          )}
          {status.capabilities.length > 0 && (
            <div className="chip-row">
              {status.capabilities.map((c) => (
                <Badge key={c} tone="info" title={`Capability: ${c}`}>
                  {c}
                </Badge>
              ))}
            </div>
          )}
        </div>
      </div>
    </Card>
  );
}

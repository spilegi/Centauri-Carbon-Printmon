import { Badge } from '../../components/Badge';
import { Card } from '../../components/Card';
import { categoryLabel } from '../../categories';
import { fmtPct01, fmtRelative, fmtTime } from '../../format';
import { severityTone, verdictTone } from '../../health';
import type { CameraStatus, MonitoringState } from '../../types';

export function CvPanel({ cv }: { cv: MonitoringState['cv'] }) {
  if (!cv) {
    return (
      <Card title="CV assessment">
        <div className="small muted">No CV assessment yet. CV runs while a print is monitored.</div>
      </Card>
    );
  }
  const signals = Object.entries(cv.signals);
  return (
    <Card title="CV assessment" actions={<span className="small muted">{fmtRelative(cv.at)}</span>}>
      {signals.length === 0 ? (
        <div className="small muted">No signals recorded.</div>
      ) : (
        <div className="signal-list">
          {signals.map(([name, value]) => (
            <div key={name} className="signal-row" title={`${name}: ${(value * 100).toFixed(0)}% severity`}>
              <span className="signal-name small">{name}</span>
              <div className="signal-bar-track">
                <div
                  className={`signal-bar signal-bar-${severityTone(value)}`}
                  style={{ width: `${Math.min(100, Math.max(0, value * 100))}%` }}
                />
              </div>
              <span className="signal-value small">{fmtPct01(value)}</span>
            </div>
          ))}
        </div>
      )}
      <div className="chip-row">
        {cv.growthRate != null && (
          <Badge tone={cv.growthRate >= 0.9 ? 'ok' : cv.growthRate >= 0.6 ? 'warn' : 'err'} title="Foreground growth vs expected (1 = on pace)">
            growth {cv.growthRate.toFixed(2)}×
          </Badge>
        )}
        {cv.motion != null && (
          <Badge tone="info" title="Motion level">
            motion {fmtPct01(cv.motion)}
          </Badge>
        )}
        {cv.frozen && (
          <Badge tone="err" title="Camera frames appear frozen">
            frozen
          </Badge>
        )}
        {cv.lightingShift && (
          <Badge tone="warn" title="Lighting shift detected">
            lighting shift
          </Badge>
        )}
      </div>
      {cv.notes.length > 0 && (
        <ul className="note-list small">
          {cv.notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
    </Card>
  );
}

export function AiPanel({ ai }: { ai: MonitoringState['ai'] }) {
  if (!ai) {
    return (
      <Card title="AI assessment">
        <div className="small muted">No AI assessment yet. AI analyses run on the configured interval during prints.</div>
      </Card>
    );
  }
  return (
    <Card title="AI assessment" actions={<span className="small muted">{fmtRelative(ai.at)}</span>}>
      <div className="chip-row">
        <Badge tone={verdictTone(ai.verdict)} title="AI verdict">
          {ai.verdict.replace(/_/g, ' ')}
        </Badge>
        {ai.category && (
          <Badge tone="info" title="Predicted failure category">
            {categoryLabel(ai.category)}
          </Badge>
        )}
        {ai.confidence != null && (
          <Badge tone="muted" title="Confidence">
            {fmtPct01(ai.confidence)} confidence
          </Badge>
        )}
        {ai.latencyMs != null && (
          <Badge tone="muted" title="AI latency">
            {ai.latencyMs} ms
          </Badge>
        )}
      </div>
      <p className="ai-explanation">{ai.explanation}</p>
      <div className="small muted">Model: {ai.model}</div>
    </Card>
  );
}

export function GcodePanel({ gcode }: { gcode: MonitoringState['gcode'] }) {
  return (
    <Card title="G-code status">
      {!gcode || !gcode.available ? (
        <div className="small muted">
          {gcode ? 'G-code analysis unavailable for the current file.' : 'No gcode status yet.'}
        </div>
      ) : (
        <>
          <div className="telemetry-row">
            <span className="telemetry-label">File</span>
            <span className="telemetry-value" title={gcode.filename ?? undefined}>
              {gcode.filename ?? '—'}
            </span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Sync quality</span>
            <span className="telemetry-value">
              <Badge tone={gcode.syncQuality === 'good' ? 'ok' : gcode.syncQuality === 'approximate' ? 'warn' : 'muted'}>
                {gcode.syncQuality}
              </Badge>
            </span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Expected layer</span>
            <span className="telemetry-value">
              {gcode.currentLayerExpected ?? '—'}
              {gcode.totalLayers ? ` / ${gcode.totalLayers}` : ''}
            </span>
          </div>
          {gcode.notes.length > 0 && (
            <ul className="note-list small">
              {gcode.notes.map((n, i) => (
                <li key={i}>{n}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </Card>
  );
}

export function CameraPanel({ camera }: { camera: CameraStatus }) {
  return (
    <Card title="Camera">
      <div className="chip-row">
        <Badge tone={camera.ok ? 'ok' : 'err'} title={camera.ok ? 'Camera OK' : 'Camera not OK'}>
          {camera.ok ? 'OK' : 'Unhealthy'}
        </Badge>
        {camera.lastFrameAt != null && (
          <Badge tone="muted" title="Last frame received">
            last frame {fmtTime(camera.lastFrameAt)} ({fmtRelative(camera.lastFrameAt)})
          </Badge>
        )}
      </div>
      {camera.url && <div className="small muted break-all">Stream: {camera.url}</div>}
    </Card>
  );
}

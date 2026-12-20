import { useCallback, useEffect, useState } from 'react';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { Skeleton } from '../components/Skeleton';
import { Table } from '../components/Table';
import { clamp, fmtDateTime, fmtDuration, fmtTime } from '../format';
import type { Tone } from '../health';
import type { HealthInfo, LogRow } from '../types';

const REFRESH_MS = 10_000;

function componentTone(v: string | boolean): Tone {
  if (typeof v === 'boolean') return v ? 'ok' : 'err';
  const s = v.toLowerCase();
  if (['ok', 'good', 'up', 'running', 'healthy'].includes(s)) return 'ok';
  if (['degraded', 'warn', 'warning', 'slow'].includes(s)) return 'warn';
  if (['err', 'error', 'down', 'failed', 'unavailable'].includes(s)) return 'err';
  return 'muted';
}

function componentLabel(v: string | boolean): string {
  return typeof v === 'boolean' ? (v ? 'OK' : 'Down') : v;
}

export function HealthPage() {
  const [health, setHealth] = useState<HealthInfo | null>(null);
  const [logs, setLogs] = useState<LogRow[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [updatedAt, setUpdatedAt] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const [h, l] = await Promise.all([api.getHealth(), api.getLogs(100)]);
      setHealth(h);
      setLogs(l);
      setError(null);
      setUpdatedAt(Date.now());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to load health');
    }
  }, []);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => void load(), REFRESH_MS);
    return () => window.clearInterval(t);
  }, [load]);

  if (!health) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>System health</h1>
        </div>
        {error && <div className="form-error">{error}</div>}
        <Skeleton style={{ height: 200 }} />
      </div>
    );
  }

  const storagePct = health.storage.maxMb > 0 ? (health.storage.usedMb / health.storage.maxMb) * 100 : 0;

  return (
    <div className="page">
      <div className="page-header">
        <h1>System health</h1>
        <span className="small muted" title={updatedAt ? fmtDateTime(Math.floor(updatedAt / 1000)) : undefined}>
          auto-refresh 10s{updatedAt ? ` — updated ${fmtTime(Math.floor(updatedAt / 1000))}` : ''}
        </span>
      </div>

      {error && <div className="form-error">{error}</div>}

      <div className="health-grid">
        <Card title="Components">
          <div className="component-list">
            {(['database', 'scheduler', 'ai', 'camera'] as const).map((name) => {
              const v = health.components[name];
              return (
                <div key={name} className="component-row">
                  <span className="component-name">{name}</span>
                  <Badge tone={componentTone(v)}>{componentLabel(v)}</Badge>
                </div>
              );
            })}
            <div className="component-row">
              <span className="component-name">printers</span>
              <Badge tone="info" title="Connected / configured printers">
                {health.components.printers}
              </Badge>
            </div>
          </div>
        </Card>

        <Card title="Resources">
          <div className="telemetry-row">
            <span className="telemetry-label">CPU</span>
            <span className="telemetry-value">{health.cpu.percent.toFixed(0)}%</span>
          </div>
          <div className="usage-bar-track">
            <div
              className={`usage-bar ${health.cpu.percent > 85 ? 'usage-bar-err' : health.cpu.percent > 60 ? 'usage-bar-warn' : 'usage-bar-ok'}`}
              style={{ width: `${clamp(health.cpu.percent, 0, 100)}%` }}
            />
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Memory</span>
            <span className="telemetry-value">{health.cpu.memPercent.toFixed(0)}%</span>
          </div>
          <div className="usage-bar-track">
            <div
              className={`usage-bar ${health.cpu.memPercent > 85 ? 'usage-bar-err' : health.cpu.memPercent > 60 ? 'usage-bar-warn' : 'usage-bar-ok'}`}
              style={{ width: `${clamp(health.cpu.memPercent, 0, 100)}%` }}
            />
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Storage</span>
            <span className="telemetry-value">
              {health.storage.usedMb} / {health.storage.maxMb} MB ({storagePct.toFixed(0)}%)
            </span>
          </div>
          <div className="usage-bar-track">
            <div
              className={`usage-bar ${storagePct > 90 ? 'usage-bar-err' : storagePct > 70 ? 'usage-bar-warn' : 'usage-bar-ok'}`}
              style={{ width: `${clamp(storagePct, 0, 100)}%` }}
            />
          </div>
        </Card>

        <Card title="System">
          <div className="telemetry-row">
            <span className="telemetry-label">Overall</span>
            <span className="telemetry-value">
              <Badge tone={health.ok ? 'ok' : 'err'}>{health.ok ? 'OK' : 'Unhealthy'}</Badge>
            </span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Uptime</span>
            <span className="telemetry-value">{fmtDuration(health.uptimeS)}</span>
          </div>
          <div className="telemetry-row">
            <span className="telemetry-label">Version</span>
            <span className="telemetry-value">{health.version}</span>
          </div>
        </Card>
      </div>

      <Card title="Recent logs">
        {!logs ? (
          <Skeleton style={{ height: 120 }} />
        ) : logs.length === 0 ? (
          <EmptyState title="No logs in the ring buffer" hint="Structured logs from all components appear here." />
        ) : (
          <Table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Level</th>
                <th>Component</th>
                <th>Message</th>
              </tr>
            </thead>
            <tbody>
              {logs.map((l, i) => (
                <tr key={i}>
                  <td className="small">{fmtTime(l.at)}</td>
                  <td>
                    <Badge
                      tone={l.level === 'error' ? 'err' : l.level === 'warning' || l.level === 'warn' ? 'warn' : l.level === 'debug' ? 'muted' : 'info'}
                    >
                      {l.level}
                    </Badge>
                  </td>
                  <td>{l.component}</td>
                  <td className="break-all">{l.message}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}

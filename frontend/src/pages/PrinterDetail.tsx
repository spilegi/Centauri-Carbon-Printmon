import { useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { api } from '../api';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { Card } from '../components/Card';
import { EmptyState } from '../components/EmptyState';
import { Skeleton } from '../components/Skeleton';
import { connectionTone, monitoringTone, printHealth } from '../health';
import { useLive } from '../live';
import type { ControlRequest, PrinterInfo } from '../types';
import { AiPanel, CameraPanel, CvPanel, GcodePanel } from './printer/AssessmentPanels';
import { ControlPanel } from './printer/ControlPanel';
import { EventsPanel } from './printer/EventsPanel';
import { LiveView } from './printer/LiveView';
import { TelemetryPanel } from './printer/TelemetryPanel';

export function PrinterDetailPage() {
  const { id = '' } = useParams();
  const { printers, statuses, refresh } = useLive();
  const [printer, setPrinter] = useState<PrinterInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [pendingAction, setPendingAction] = useState<ControlRequest['action'] | null>(null);

  // Prefer the live list; fall back to a direct fetch (deep link / list not loaded yet).
  useEffect(() => {
    let cancelled = false;
    const fromList = printers.find((p) => p.id === id);
    if (fromList) {
      setPrinter(fromList);
      setLoadError(null);
      return;
    }
    api
      .getPrinter(id)
      .then((p) => {
        if (!cancelled) {
          setPrinter(p);
          setLoadError(null);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setPrinter(null);
          setLoadError('Printer not found');
        }
      });
    return () => {
      cancelled = true;
    };
  }, [id, printers]);

  if (loadError) {
    return (
      <div className="page">
        <EmptyState
          title={loadError}
          hint="The printer may have been removed."
          action={
            <Link to="/" className="btn btn-primary" title="Back to dashboard">
              Back to dashboard
            </Link>
          }
        />
      </div>
    );
  }

  if (!printer) {
    return (
      <div className="page">
        <Skeleton style={{ height: 32, width: 240, marginBottom: 16 }} />
        <div className="detail-grid">
          <Skeleton style={{ height: 320 }} />
          <Skeleton style={{ height: 320 }} />
        </div>
      </div>
    );
  }

  const status = statuses[id] ?? printer.status;
  const health = printHealth(status);

  return (
    <div className="page">
      <div className="page-header">
        <div className="page-header-left">
          <h1>{printer.name}</h1>
          <span className="small muted">
            {printer.ip}:{printer.port}
          </span>
        </div>
        <div className="page-header-right">
          {status && (
            <>
              <Badge tone={connectionTone(status)} title={status.connected ? 'SDCP connected' : 'SDCP disconnected'}>
                {status.connected ? 'Connected' : 'Offline'}
              </Badge>
              <Badge tone={health.tone} title="Print health">
                {health.label}
              </Badge>
              <Badge tone={monitoringTone(status.monitoring.state)} title="Monitoring state">
                {status.monitoring.state}
              </Badge>
            </>
          )}
          <Link to={`/settings/printer/${printer.id}`} className="btn btn-secondary btn-sm" title="Printer settings">
            Settings
          </Link>
          <Button size="sm" onClick={() => void refresh()} title="Refresh status now">
            Refresh
          </Button>
        </div>
      </div>

      {!status ? (
        <Card>
          <div className="small muted">
            No telemetry yet. PrintGuard is connecting to the printer over SDCP…
          </div>
        </Card>
      ) : (
        <div className="detail-grid">
          <div className="detail-col">
            <LiveView printerId={printer.id} streamUrl={api.streamUrl(printer.id)} />
            <ControlPanel
              printerId={printer.id}
              status={status}
              pendingAction={pendingAction}
              setPendingAction={setPendingAction}
              onActionResult={() => void refresh()}
            />
            <TelemetryPanel status={status} />
          </div>
          <div className="detail-col">
            <AiPanel ai={status.monitoring.ai} />
            <CvPanel cv={status.monitoring.cv} />
            <GcodePanel gcode={status.monitoring.gcode} />
            <CameraPanel camera={status.camera} />
            <EventsPanel printerId={printer.id} />
          </div>
        </div>
      )}
    </div>
  );
}

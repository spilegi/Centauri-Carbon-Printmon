import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { api, ApiError } from '../api';
import { useLive } from '../live';
import { useToast } from '../toast';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { EmptyState } from '../components/EmptyState';
import { FormField } from '../components/FormField';
import { Modal } from '../components/Modal';
import { PrinterCard } from '../components/PrinterCard';
import { SkeletonCard } from '../components/Skeleton';
import { categoryLabel } from '../categories';
import { fmtRelative } from '../format';
import { validatePrinterBasics } from '../validators';
import type { FieldErrors } from '../validators';

const BANNER_WINDOW_S = 6 * 3600;

export function AddPrinterModal({ onClose }: { onClose: () => void }) {
  const toast = useToast();
  const { refresh } = useLive();
  const [name, setName] = useState('');
  const [ip, setIp] = useState('');
  const [port, setPort] = useState('3030');
  const [errors, setErrors] = useState<FieldErrors>({});
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    const portNum = Number(port);
    const errs = validatePrinterBasics({ name, ip, port: portNum });
    setErrors(errs);
    if (Object.keys(errs).length > 0) return;
    setBusy(true);
    try {
      const p = await api.createPrinter({ name: name.trim(), ip: ip.trim(), port: portNum });
      toast.push('success', `Printer "${p.name}" added`);
      await refresh();
      onClose();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to add printer');
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      title="Add printer"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose} title="Cancel">
            Cancel
          </Button>
          <Button variant="primary" loading={busy} onClick={submit} title="Add printer">
            Add printer
          </Button>
        </>
      }
    >
      <FormField label="Name" htmlFor="ap-name" error={errors.name} required>
        <input id="ap-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="Workshop printer" />
      </FormField>
      <FormField label="IP address" htmlFor="ap-ip" error={errors.ip} hint="SDCP address of the printer" required>
        <input id="ap-ip" value={ip} onChange={(e) => setIp(e.target.value)} placeholder="192.168.1.50" />
      </FormField>
      <FormField label="Port" htmlFor="ap-port" error={errors.port}>
        <input id="ap-port" type="number" value={port} onChange={(e) => setPort(e.target.value)} />
      </FormField>
    </Modal>
  );
}

export function DashboardPage() {
  const { printers, statuses, recentFailures, mode, loaded } = useLive();
  const [showAdd, setShowAdd] = useState(false);
  const [bannerDismissed, setBannerDismissed] = useState(false);

  const nowS = Math.floor(Date.now() / 1000);
  const bannerFailures = useMemo(
    () =>
      recentFailures
        .filter((f) => nowS - f.detectedAt <= BANNER_WINDOW_S)
        .slice(0, 3),
    [recentFailures, nowS],
  );
  const showBanner = bannerFailures.length > 0 && !bannerDismissed;

  const printerName = (id: string) => printers.find((p) => p.id === id)?.name ?? id;

  return (
    <div className="page">
      <div className="page-header">
        <h1>Dashboard</h1>
        <Button variant="primary" onClick={() => setShowAdd(true)} title="Add a printer">
          Add printer
        </Button>
      </div>

      {showBanner && (
        <div className="failure-banner" role="alert">
          <div className="failure-banner-items">
            {bannerFailures.map((f) => (
              <Link key={f.id} to="/failures" className="failure-banner-item" title="Open failure history">
                <Badge tone="err">{categoryLabel(f.category)}</Badge>
                <span>
                  {printerName(f.printerId)} — {fmtRelative(f.detectedAt)}
                  {f.resolvedAt == null ? ' (active)' : ''}
                </span>
              </Link>
            ))}
          </div>
          <div className="failure-banner-actions">
            <Link to="/failures" className="btn btn-ghost btn-sm" title="Open failure history">
              View all
            </Link>
            <button
              type="button"
              className="toast-close"
              title="Dismiss banner"
              aria-label="Dismiss failure banner"
              onClick={() => setBannerDismissed(true)}
            >
              ×
            </button>
          </div>
        </div>
      )}

      {!loaded ? (
        <div className="printer-grid">
          <SkeletonCard />
          <SkeletonCard />
        </div>
      ) : printers.length === 0 ? (
        mode === 'offline' ? (
          <EmptyState
            title="Cannot reach the PrintGuard server"
            hint="Check that the backend is running, then retry."
          />
        ) : (
          <EmptyState
            title="No printers yet"
            hint="Add your first printer to start monitoring. PrintGuard connects over SDCP and never sends unknown commands mid-print."
            action={
              <Button variant="primary" onClick={() => setShowAdd(true)} title="Add a printer">
                Add printer
              </Button>
            }
          />
        )
      ) : (
        <div className="printer-grid">
          {printers.map((p) => (
            <PrinterCard key={p.id} printer={p} status={statuses[p.id] ?? p.status} />
          ))}
        </div>
      )}

      {showAdd && <AddPrinterModal onClose={() => setShowAdd(false)} />}
    </div>
  );
}

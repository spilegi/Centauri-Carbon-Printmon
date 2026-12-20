import { useEffect, useState } from 'react';
import { api, ApiError } from '../api';
import { Badge } from '../components/Badge';
import { Button } from '../components/Button';
import { Card } from '../components/Card';
import { ConfirmDialog } from '../components/Modal';
import { EmptyState } from '../components/EmptyState';
import { FormField } from '../components/FormField';
import { Skeleton } from '../components/Skeleton';
import { Table } from '../components/Table';
import { fmtDateTime, fmtRelative } from '../format';
import { useLive } from '../live';
import { useToast } from '../toast';
import { validateMaintenance } from '../validators';
import type { FieldErrors } from '../validators';
import type { MaintenanceItem } from '../types';

export function MaintenancePage() {
  const toast = useToast();
  const { printers } = useLive();
  const [items, setItems] = useState<MaintenanceItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState('');
  const [printerId, setPrinterId] = useState('');
  const [intervalHours, setIntervalHours] = useState('168');
  const [notes, setNotes] = useState('');
  const [errors, setErrors] = useState<FieldErrors>({});
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<MaintenanceItem | null>(null);
  const [doneBusy, setDoneBusy] = useState<string | null>(null);

  const load = async () => {
    try {
      const list = await api.listMaintenance();
      setItems(list);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to load maintenance items');
      setItems([]);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const add = async () => {
    const errs = validateMaintenance({ name, intervalHours: Number(intervalHours) });
    setErrors(errs);
    if (Object.keys(errs).length > 0) return;
    setBusy(true);
    try {
      await api.addMaintenance({
        name: name.trim(),
        intervalHours: Number(intervalHours),
        ...(printerId ? { printerId } : {}),
        ...(notes.trim() ? { notes: notes.trim() } : {}),
      });
      setName('');
      setNotes('');
      toast.push('success', 'Maintenance item added');
      await load();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to add item');
    } finally {
      setBusy(false);
    }
  };

  const markDone = async (item: MaintenanceItem) => {
    setDoneBusy(item.id);
    try {
      await api.markMaintenanceDone(item.id);
      toast.push('success', `"${item.name}" marked done`);
      await load();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to mark done');
    } finally {
      setDoneBusy(null);
    }
  };

  const doDelete = async () => {
    if (!confirmDelete) return;
    try {
      await api.deleteMaintenance(confirmDelete.id);
      toast.push('success', 'Item removed');
      setConfirmDelete(null);
      await load();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to remove item');
    }
  };

  const printerName = (id: string | null) => (id ? (printers.find((p) => p.id === id)?.name ?? id) : 'All printers');

  return (
    <div className="page">
      <div className="page-header">
        <h1>Maintenance</h1>
      </div>

      <Card title="Add maintenance item">
        <div className="form-grid">
          <FormField label="Name" htmlFor="mt-name" error={errors.name} required>
            <input id="mt-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. Clean build plate, lubricate rods" />
          </FormField>
          <FormField label="Printer" htmlFor="mt-printer" hint="Leave empty for a global item">
            <select id="mt-printer" value={printerId} onChange={(e) => setPrinterId(e.target.value)} title="Choose a printer">
              <option value="">All printers</option>
              {printers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Interval (hours)" htmlFor="mt-interval" error={errors.intervalHours} required>
            <input id="mt-interval" type="number" min={0.1} step={0.1} value={intervalHours} onChange={(e) => setIntervalHours(e.target.value)} />
          </FormField>
          <FormField label="Notes" htmlFor="mt-notes">
            <input id="mt-notes" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Optional" />
          </FormField>
        </div>
        <Button variant="primary" loading={busy} onClick={() => void add()} title="Add maintenance item">
          Add item
        </Button>
      </Card>

      <Card title="Items">
        {error && <div className="form-error">{error}</div>}
        {!items ? (
          <Skeleton style={{ height: 120 }} />
        ) : items.length === 0 ? (
          <EmptyState
            title="No maintenance items"
            hint="Add recurring tasks (nozzle changes, bed cleaning, belt checks) and PrintGuard will track when they are due."
          />
        ) : (
          <Table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Printer</th>
                <th>Interval</th>
                <th>Last done</th>
                <th>Next due</th>
                <th>Status</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.id} className={it.overdue ? 'row-overdue' : undefined}>
                  <td>
                    {it.name}
                    {it.notes && <div className="small muted">{it.notes}</div>}
                  </td>
                  <td>{printerName(it.printerId)}</td>
                  <td>{it.intervalHours} h</td>
                  <td title={it.lastDoneAt != null ? fmtDateTime(it.lastDoneAt) : undefined}>
                    {it.lastDoneAt != null ? fmtRelative(it.lastDoneAt) : 'never'}
                  </td>
                  <td title={it.nextDueAt != null ? fmtDateTime(it.nextDueAt) : undefined}>
                    {it.nextDueAt != null ? fmtRelative(it.nextDueAt) : '—'}
                  </td>
                  <td>
                    {it.overdue ? <Badge tone="err">overdue</Badge> : <Badge tone="ok">ok</Badge>}
                  </td>
                  <td>
                    <div className="row-actions">
                      <Button size="sm" loading={doneBusy === it.id} onClick={() => void markDone(it)} title="Mark as done now">
                        Mark done
                      </Button>
                      <Button size="sm" variant="danger" onClick={() => setConfirmDelete(it)} title="Remove this item">
                        Remove
                      </Button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>

      <ConfirmDialog
        open={confirmDelete !== null}
        title="Remove maintenance item?"
        message={
          <>
            Remove <strong>{confirmDelete?.name}</strong>? History of past completions for this item will be lost.
          </>
        }
        confirmLabel="Remove"
        danger
        onCancel={() => setConfirmDelete(null)}
        onConfirm={() => void doDelete()}
      />
    </div>
  );
}

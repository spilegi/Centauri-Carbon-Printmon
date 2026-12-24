import { useCallback, useEffect, useState } from 'react';
import { api, ApiError } from '../../api';
import { Badge } from '../../components/Badge';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { ConfirmDialog, Modal } from '../../components/Modal';
import { EmptyState } from '../../components/EmptyState';
import { FormField } from '../../components/FormField';
import { Spinner } from '../../components/Skeleton';
import { fmtBytes } from '../../format';
import { useToast } from '../../toast';
import type { ControlRequest, PrinterFile, PrinterStatus } from '../../types';

const EXPECTED_STATE: Record<ControlRequest['action'], string[]> = {
  start: ['printing', 'preheating', 'homing'],
  pause: ['paused', 'pausing'],
  resume: ['printing', 'resuming', 'preheating'],
  stop: ['idle', 'stopped', 'complete'],
};

const ACTION_LABEL: Record<ControlRequest['action'], string> = {
  start: 'Start',
  pause: 'Pause',
  resume: 'Resume',
  stop: 'Stop',
};

function FilePickerModal({
  printerId,
  onClose,
  onStarted,
}: {
  printerId: string;
  onClose: () => void;
  onStarted: () => void;
}) {
  const toast = useToast();
  const [files, setFiles] = useState<PrinterFile[] | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [startLayer, setStartLayer] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [uploading, setUploading] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await api.listFiles(printerId);
      setFiles(res.files);
      setError(null);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Failed to load files');
      setFiles([]);
    }
  }, [printerId]);

  useEffect(() => {
    void load();
  }, [load]);

  const start = async () => {
    if (!selected) return;
    setBusy(true);
    try {
      const body: ControlRequest = { action: 'start', filename: selected };
      const layer = Number(startLayer);
      if (startLayer.trim() !== '' && Number.isFinite(layer) && layer > 0) body.startLayer = layer;
      const res = await api.controlPrinter(printerId, body);
      toast.push(res.ok ? 'success' : 'error', res.message);
      onStarted();
      onClose();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to start print');
    } finally {
      setBusy(false);
    }
  };

  const upload = async (file: File) => {
    setUploading(true);
    try {
      const res = await api.uploadFile(printerId, file);
      toast.push('success', `Uploaded ${res.name}`);
      await load();
      setSelected(res.name);
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Upload failed');
    } finally {
      setUploading(false);
    }
  };

  const remove = async (f: PrinterFile) => {
    try {
      const res = await api.deleteFiles(printerId, [f.name]);
      if (res.ok) {
        toast.push('success', `Deleted ${f.name}`);
        if (selected === f.name) setSelected(null);
        await load();
      } else {
        toast.error(res.errors?.join(', ') ?? 'Delete failed');
      }
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Delete failed');
    }
  };

  return (
    <Modal
      title="Start print"
      onClose={onClose}
      wide
      footer={
        <>
          <Button onClick={onClose} title="Cancel">
            Cancel
          </Button>
          <Button variant="primary" loading={busy} disabled={!selected} onClick={start} title="Start the selected file">
            Start print
          </Button>
        </>
      }
    >
      {error && <div className="form-error">{error}</div>}
      {!files ? (
        <Spinner label="Loading files" />
      ) : files.length === 0 ? (
        <EmptyState title="No files on the printer" hint="Upload an .bgcode/.gcode file below." />
      ) : (
        <div className="file-list" role="listbox" aria-label="Printer files">
          {files.map((f) => (
            <div
              key={f.name}
              role="option"
              aria-selected={selected === f.name}
              className={['file-row', selected === f.name ? 'file-row-selected' : ''].filter(Boolean).join(' ')}
              onClick={() => setSelected(f.name)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') setSelected(f.name);
              }}
              tabIndex={0}
              title={f.name}
            >
              <input
                type="radio"
                name="start-file"
                checked={selected === f.name}
                onChange={() => setSelected(f.name)}
                aria-label={`Select ${f.name}`}
                onClick={(e) => e.stopPropagation()}
              />
              <span className="file-name">{f.name}</span>
              <span className="file-meta small muted">{fmtBytes(f.size)}</span>
              {f.layers != null && <span className="file-meta small muted">{f.layers} layers</span>}
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                title={`Delete ${f.name}`}
                aria-label={`Delete ${f.name}`}
                onClick={(e) => {
                  e.stopPropagation();
                  void remove(f);
                }}
              >
                🗑
              </button>
            </div>
          ))}
        </div>
      )}
      <div className="upload-row">
        <label className="btn btn-secondary btn-sm file-upload-btn" title="Upload a file to the printer">
          {uploading ? 'Uploading…' : 'Upload file'}
          <input
            type="file"
            accept=".bgcode,.gcode,.gco"
            disabled={uploading}
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void upload(f);
              e.target.value = '';
            }}
          />
        </label>
        <FormField label="Start layer (optional)" htmlFor="start-layer">
          <input
            id="start-layer"
            type="number"
            min={1}
            value={startLayer}
            onChange={(e) => setStartLayer(e.target.value)}
            placeholder="1"
          />
        </FormField>
      </div>
    </Modal>
  );
}

export function ControlPanel({
  printerId,
  status,
  onActionResult,
  pendingAction,
  setPendingAction,
}: {
  printerId: string;
  status: PrinterStatus | undefined;
  onActionResult: () => void;
  pendingAction: ControlRequest['action'] | null;
  setPendingAction: (a: ControlRequest['action'] | null) => void;
}) {
  const toast = useToast();
  const [showPicker, setShowPicker] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [busy, setBusy] = useState<ControlRequest['action'] | null>(null);

  // Clear pending state once telemetry confirms the action (or after 30s).
  useEffect(() => {
    if (!pendingAction) return;
    const expected = EXPECTED_STATE[pendingAction];
    if (status && expected.includes(status.print.state)) {
      setPendingAction(null);
      return;
    }
    const t = window.setTimeout(() => setPendingAction(null), 30_000);
    return () => window.clearTimeout(t);
  }, [pendingAction, status, setPendingAction]);

  const send = async (action: ControlRequest['action'], filename?: string) => {
    setBusy(action);
    try {
      const res = await api.controlPrinter(printerId, { action, ...(filename ? { filename } : {}) });
      toast.push(res.ok ? 'success' : 'error', res.message);
      if (res.ok && res.pending) setPendingAction(action);
      onActionResult();
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : `${ACTION_LABEL[action]} failed`);
    } finally {
      setBusy(null);
    }
  };

  const printState = status?.print.state ?? 'unknown';
  const canPause = ['printing', 'pausing'].includes(printState);
  const canResume = printState === 'paused';
  const canStop = ['printing', 'pausing', 'paused', 'preheating'].includes(printState);
  const canStart = ['idle', 'complete', 'stopped', 'error'].includes(printState);

  return (
    <Card
      title="Print control"
      actions={
        pendingAction ? (
          <Badge tone="warn" title="Waiting for telemetry to confirm">
            {ACTION_LABEL[pendingAction]} — awaiting telemetry
          </Badge>
        ) : undefined
      }
    >
      <div className="control-buttons">
        <Button
          variant="primary"
          disabled={!canStart}
          loading={busy === 'start'}
          onClick={() => setShowPicker(true)}
          title={canStart ? 'Choose a file and start printing' : 'No print can be started right now'}
        >
          ▶ Start
        </Button>
        <Button
          disabled={!canPause}
          loading={busy === 'pause'}
          onClick={() => void send('pause')}
          title={canPause ? 'Pause the print' : 'Print is not running'}
        >
          ⏸ Pause
        </Button>
        <Button
          disabled={!canResume}
          loading={busy === 'resume'}
          onClick={() => void send('resume')}
          title={canResume ? 'Resume the print' : 'Print is not paused'}
        >
          ⏵ Resume
        </Button>
        <Button
          variant="danger"
          disabled={!canStop}
          loading={busy === 'stop'}
          onClick={() => setConfirmStop(true)}
          title={canStop ? 'Stop the print' : 'Nothing to stop'}
        >
          ⏹ Stop
        </Button>
      </div>
      <div className="small muted">
        Commands are only sent when telemetry can verify them — PrintGuard never claims success beyond what the
        printer confirms.
      </div>

      {showPicker && (
        <FilePickerModal
          printerId={printerId}
          onClose={() => setShowPicker(false)}
          onStarted={() => {
            onActionResult();
          }}
        />
      )}

      <ConfirmDialog
        open={confirmStop}
        title="Stop print?"
        message={
          <>
            Stop <strong>{status?.print.filename ?? 'the current print'}</strong>? The job will be recorded as
            cancelled/interrupted in history.
          </>
        }
        confirmLabel="Stop print"
        danger
        busy={busy === 'stop'}
        onCancel={() => setConfirmStop(false)}
        onConfirm={async () => {
          await send('stop');
          setConfirmStop(false);
        }}
      />
    </Card>
  );
}

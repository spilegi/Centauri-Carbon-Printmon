import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { api, ApiError } from '../../api';
import { Badge } from '../../components/Badge';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { ConfirmDialog } from '../../components/Modal';
import { FormField } from '../../components/FormField';
import { RoiEditor } from '../../components/RoiEditor';
import { Skeleton } from '../../components/Skeleton';
import { FAILURE_CATEGORIES, categoryLabel } from '../../categories';
import { useToast } from '../../toast';
import { validatePausePolicy, validatePrinterBasics, validateSensitivity } from '../../validators';
import type { FieldErrors } from '../../validators';
import type { CategoryMode } from '../../types';
import type { NormRect } from '../../roi';
import { contractToRect, rectToContract } from '../../roi';

const MODES: CategoryMode[] = ['disabled', 'monitor', 'auto_pause'];

interface CatRow {
  mode: CategoryMode;
  sensitivity: number;
}

function defaultCatRows(): Record<string, CatRow> {
  const out: Record<string, CatRow> = {};
  for (const c of FAILURE_CATEGORIES) out[c] = { mode: 'monitor', sensitivity: 0.5 };
  return out;
}

export function PrinterSettingsPage() {
  const { id = '' } = useParams();
  const navigate = useNavigate();
  const toast = useToast();

  const [name, setName] = useState('');
  const [ip, setIp] = useState('');
  const [port, setPort] = useState('8081');
  const [controlMode, setControlMode] = useState<CategoryMode>('monitor');
  const [monitorIntervalS, setMonitorIntervalS] = useState('30');
  const [cvIntervalS, setCvIntervalS] = useState('10');
  const [aiIntervalS, setAiIntervalS] = useState('60');
  const [catRows, setCatRows] = useState<Record<string, CatRow>>(defaultCatRows());
  const [pause, setPause] = useState({ minConfidence: '0.7', confirmObservations: '2', cooldownS: '300', verifyTimeoutS: '120' });
  const [roi, setRoi] = useState<NormRect[]>([]);
  const [calibrated, setCalibrated] = useState(false);
  const [filamentProfile, setFilamentProfile] = useState('');
  const [aiEnabled, setAiEnabled] = useState(false);
  const [aiModel, setAiModel] = useState('');
  const [aiPrompt, setAiPrompt] = useState('');
  const [snapshotNonce, setSnapshotNonce] = useState(0);

  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [errors, setErrors] = useState<FieldErrors>({});
  const [saveBusy, setSaveBusy] = useState(false);
  const [testResult, setTestResult] = useState<{ ok: boolean; latencyMs: number; error?: string } | null>(null);
  const [testBusy, setTestBusy] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [purgeHistory, setPurgeHistory] = useState(false);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [calFile, setCalFile] = useState<File | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .getPrinter(id)
      .then((p) => {
        if (cancelled) return;
        setName(p.name);
        setIp(p.ip);
        setPort(String(p.port));
        const s = p.settings;
        setControlMode(s.controlMode);
        setMonitorIntervalS(String(s.monitorIntervalS));
        setCvIntervalS(String(s.cvIntervalS));
        setAiIntervalS(String(s.aiIntervalS));
        const rows = defaultCatRows();
        for (const c of FAILURE_CATEGORIES) {
          const mode = s.categoryModes?.[c];
          const sens = s.categorySensitivity?.[c];
          if (mode && MODES.includes(mode)) rows[c].mode = mode;
          if (typeof sens === 'number' && Number.isFinite(sens)) rows[c].sensitivity = sens;
        }
        // Preserve any non-canonical categories the backend may know about.
        for (const [k, v] of Object.entries(s.categoryModes ?? {})) {
          if (!(k in rows) && MODES.includes(v)) rows[k] = { mode: v, sensitivity: s.categorySensitivity?.[k] ?? 0.5 };
        }
        setCatRows(rows);
        setPause({
          minConfidence: String(s.pause.minConfidence),
          confirmObservations: String(s.pause.confirmObservations),
          cooldownS: String(s.pause.cooldownS),
          verifyTimeoutS: String(s.pause.verifyTimeoutS),
        });
        setRoi((s.camera.roi ?? []).map(contractToRect).filter((r): r is NormRect => r !== null));
        setCalibrated(s.camera.calibrated);
        setFilamentProfile(s.camera.filamentProfile ?? '');
        setAiEnabled(s.ai?.enabled ?? false);
        setAiModel(s.ai?.model ?? '');
        setAiPrompt(s.ai?.systemPrompt ?? '');
        setLoadError(null);
        setLoaded(true);
      })
      .catch((e) => {
        if (!cancelled) {
          setLoadError(e instanceof ApiError ? e.message : 'Failed to load printer');
          setLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  const snapshotUrl = useMemo(() => `${api.snapshotUrl(id)}?t=${snapshotNonce}`, [id, snapshotNonce]);

  const save = async () => {
    const portNum = Number(port);
    const errs: FieldErrors = { ...validatePrinterBasics({ name, ip, port: portNum }) };
    const pauseNums = {
      minConfidence: Number(pause.minConfidence),
      confirmObservations: Number(pause.confirmObservations),
      cooldownS: Number(pause.cooldownS),
      verifyTimeoutS: Number(pause.verifyTimeoutS),
    };
    Object.assign(errs, Object.fromEntries(Object.entries(validatePausePolicy(pauseNums)).map(([k, v]) => [`pause.${k}`, v])));
    for (const [cat, row] of Object.entries(catRows)) {
      const se = validateSensitivity(row.sensitivity);
      if (se) errs[`sens.${cat}`] = se;
    }
    const mi = Number(monitorIntervalS);
    const ci = Number(cvIntervalS);
    const ai = Number(aiIntervalS);
    if (!Number.isFinite(mi) || mi < 5) errs.monitorIntervalS = 'Must be ≥ 5 s';
    if (!Number.isFinite(ci) || ci < 2) errs.cvIntervalS = 'Must be ≥ 2 s';
    if (!Number.isFinite(ai) || ai < 10) errs.aiIntervalS = 'Must be ≥ 10 s';
    if (aiEnabled && !aiModel.trim()) errs.aiModel = 'Model is required when the AI override is enabled';
    setErrors(errs);
    if (Object.keys(errs).length > 0) {
      toast.error('Please fix the highlighted fields');
      return;
    }

    setSaveBusy(true);
    try {
      await api.updatePrinter(id, {
        name: name.trim(),
        ip: ip.trim(),
        port: portNum,
        settings: {
          controlMode,
          monitorIntervalS: mi,
          cvIntervalS: ci,
          aiIntervalS: ai,
          categoryModes: Object.fromEntries(Object.entries(catRows).map(([k, v]) => [k, v.mode])),
          categorySensitivity: Object.fromEntries(Object.entries(catRows).map(([k, v]) => [k, v.sensitivity])),
          pause: pauseNums,
          camera: {
            roi: roi.length > 0 ? roi.map(rectToContract) : null,
            headMask: null,
            calibrated,
            filamentProfile: filamentProfile.trim() || null,
          },
          ai: aiEnabled ? { enabled: true, model: aiModel.trim(), systemPrompt: aiPrompt.trim() || null } : null,
        },
      });
      toast.push('success', 'Printer settings saved');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to save settings');
    } finally {
      setSaveBusy(false);
    }
  };

  const testConnection = async () => {
    setTestBusy(true);
    setTestResult(null);
    try {
      const res = await api.testPrinter(id);
      setTestResult({ ok: res.ok, latencyMs: res.latencyMs, ...(res.error ? { error: res.error } : {}) });
    } catch (e) {
      setTestResult({ ok: false, latencyMs: 0, error: e instanceof ApiError ? e.message : 'Test failed' });
    } finally {
      setTestBusy(false);
    }
  };

  const runCalibration = async () => {
    if (!calFile) {
      toast.error('Choose a calibration image first');
      return;
    }
    try {
      await api.calibrate(id, calFile, roi.length > 0 ? roi.map(rectToContract) : undefined);
      toast.push('success', 'Calibration image uploaded');
      setCalFile(null);
      setSnapshotNonce((n) => n + 1);
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Calibration failed');
    }
  };

  const remove = async () => {
    setRemoveBusy(true);
    try {
      await api.deletePrinter(id, purgeHistory);
      toast.push('success', 'Printer removed');
      navigate('/', { replace: true });
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to remove printer');
      setRemoveBusy(false);
    }
  };

  if (!loaded) {
    return (
      <div className="page">
        <Skeleton style={{ height: 32, width: 240, marginBottom: 16 }} />
        <Skeleton style={{ height: 300 }} />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="page">
        <div className="form-error">{loadError}</div>
      </div>
    );
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1>Printer settings</h1>
        <div className="page-header-right">
          <Button onClick={() => navigate(-1)} title="Go back">
            Back
          </Button>
          <Button variant="primary" loading={saveBusy} onClick={() => void save()} title="Save all settings">
            Save changes
          </Button>
        </div>
      </div>

      <Card title="Basics">
        <div className="form-grid">
          <FormField label="Name" htmlFor="ps-name" error={errors.name} required>
            <input id="ps-name" value={name} onChange={(e) => setName(e.target.value)} />
          </FormField>
          <FormField label="IP address" htmlFor="ps-ip" error={errors.ip} required>
            <input id="ps-ip" value={ip} onChange={(e) => setIp(e.target.value)} />
          </FormField>
          <FormField label="Port" htmlFor="ps-port" error={errors.port}>
            <input id="ps-port" type="number" value={port} onChange={(e) => setPort(e.target.value)} />
          </FormField>
        </div>
        <div className="inline-row">
          <Button loading={testBusy} onClick={() => void testConnection()} title="Test the SDCP connection to this printer">
            Test connection
          </Button>
          {testResult && (
            <span className="inline-result">
              <Badge tone={testResult.ok ? 'ok' : 'err'}>{testResult.ok ? 'OK' : 'Failed'}</Badge>
              {testResult.ok && <span className="small muted"> {testResult.latencyMs} ms</span>}
              {testResult.error && <span className="small text-err"> {testResult.error}</span>}
            </span>
          )}
        </div>
      </Card>

      <Card title="Monitoring mode">
        <div className="form-grid">
          <FormField
            label="Control mode"
            htmlFor="ps-mode"
            hint="Global mode for this printer. Per-category modes below override it."
          >
            <select id="ps-mode" value={controlMode} onChange={(e) => setControlMode(e.target.value as CategoryMode)} title="Control mode">
              {MODES.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Monitor interval (s)" htmlFor="ps-monitor-int" error={errors.monitorIntervalS}>
            <input id="ps-monitor-int" type="number" value={monitorIntervalS} onChange={(e) => setMonitorIntervalS(e.target.value)} />
          </FormField>
          <FormField label="CV interval (s)" htmlFor="ps-cv-int" error={errors.cvIntervalS}>
            <input id="ps-cv-int" type="number" value={cvIntervalS} onChange={(e) => setCvIntervalS(e.target.value)} />
          </FormField>
          <FormField label="AI interval (s)" htmlFor="ps-ai-int" error={errors.aiIntervalS}>
            <input id="ps-ai-int" type="number" value={aiIntervalS} onChange={(e) => setAiIntervalS(e.target.value)} />
          </FormField>
        </div>
      </Card>

      <Card title="Per-category modes & sensitivity">
        <div className="table-wrap">
          <table className="table">
            <thead>
              <tr>
                <th>Category</th>
                <th>Mode</th>
                <th>Sensitivity (0–1)</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(catRows).map(([cat, row]) => (
                <tr key={cat}>
                  <td>{categoryLabel(cat)}</td>
                  <td>
                    <select
                      value={row.mode}
                      aria-label={`Mode for ${cat}`}
                      title={`Mode for ${cat}`}
                      onChange={(e) =>
                        setCatRows((prev) => ({ ...prev, [cat]: { ...prev[cat], mode: e.target.value as CategoryMode } }))
                      }
                    >
                      {MODES.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </td>
                  <td>
                    <div className="sens-cell">
                      <input
                        type="range"
                        min={0}
                        max={1}
                        step={0.05}
                        value={row.sensitivity}
                        aria-label={`Sensitivity for ${cat}`}
                        title={`Sensitivity for ${cat}`}
                        onChange={(e) =>
                          setCatRows((prev) => ({ ...prev, [cat]: { ...prev[cat], sensitivity: Number(e.target.value) } }))
                        }
                      />
                      <input
                        type="number"
                        min={0}
                        max={1}
                        step={0.05}
                        value={row.sensitivity}
                        aria-label={`Sensitivity value for ${cat}`}
                        onChange={(e) =>
                          setCatRows((prev) => ({
                            ...prev,
                            [cat]: { ...prev[cat], sensitivity: Number(e.target.value) },
                          }))
                        }
                      />
                    </div>
                    {errors[`sens.${cat}`] && <div className="field-err">{errors[`sens.${cat}`]}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <Card title="Pause policy">
        <div className="form-grid">
          <FormField label="Min confidence (0–1)" htmlFor="ps-min-conf" error={errors['pause.minConfidence']}>
            <input id="ps-min-conf" type="number" step={0.05} min={0} max={1} value={pause.minConfidence} onChange={(e) => setPause({ ...pause, minConfidence: e.target.value })} />
          </FormField>
          <FormField label="Confirm observations" htmlFor="ps-confirm" error={errors['pause.confirmObservations']} hint="Consecutive observations required before auto-pausing">
            <input id="ps-confirm" type="number" min={1} value={pause.confirmObservations} onChange={(e) => setPause({ ...pause, confirmObservations: e.target.value })} />
          </FormField>
          <FormField label="Cooldown (s)" htmlFor="ps-cooldown" error={errors['pause.cooldownS']}>
            <input id="ps-cooldown" type="number" value={pause.cooldownS} onChange={(e) => setPause({ ...pause, cooldownS: e.target.value })} />
          </FormField>
          <FormField label="Verify timeout (s)" htmlFor="ps-verify" error={errors['pause.verifyTimeoutS']}>
            <input id="ps-verify" type="number" value={pause.verifyTimeoutS} onChange={(e) => setPause({ ...pause, verifyTimeoutS: e.target.value })} />
          </FormField>
        </div>
      </Card>

      <Card
        title="Camera"
        actions={
          <label className="checkbox-row" title="Mark this camera as calibrated">
            <input type="checkbox" checked={calibrated} onChange={(e) => setCalibrated(e.target.checked)} />
            Calibrated
          </label>
        }
      >
        <p className="small muted">
          Drag rectangles over the build plate to define the region of interest (ROI). Coordinates are stored
          normalized (0–1) relative to the snapshot.
        </p>
        <RoiEditor imageUrl={snapshotUrl} rects={roi} onChange={setRoi} />
        <div className="inline-row">
          <FormField label="Filament profile" htmlFor="ps-filament" hint="Optional profile name for this printer's filament">
            <input id="ps-filament" value={filamentProfile} onChange={(e) => setFilamentProfile(e.target.value)} placeholder="e.g. PETG black" />
          </FormField>
        </div>
        <div className="inline-row">
          <label className="btn btn-secondary btn-sm file-upload-btn" title="Upload a calibration image">
            {calFile ? calFile.name : 'Choose calibration image'}
            <input
              type="file"
              accept="image/*"
              onChange={(e) => {
                setCalFile(e.target.files?.[0] ?? null);
                e.target.value = '';
              }}
            />
          </label>
          <Button onClick={() => void runCalibration()} disabled={!calFile} title="Upload image and store mm→px calibration">
            Upload & calibrate
          </Button>
          <Button variant="ghost" onClick={() => setSnapshotNonce((n) => n + 1)} title="Refresh the snapshot used for ROI editing">
            Refresh snapshot
          </Button>
        </div>
        {roi.length > 0 && (
          <div className="small muted">Stored ROI: {roi.map((r, i) => `[${i + 1}: ${r.x}, ${r.y}, ${r.w}, ${r.h}]`).join(' ')}</div>
        )}
      </Card>

      <Card title="AI override">
        <label className="checkbox-row" title="Enable a printer-specific AI override">
          <input type="checkbox" checked={aiEnabled} onChange={(e) => setAiEnabled(e.target.checked)} />
          Use printer-specific AI settings (overrides global)
        </label>
        {aiEnabled && (
          <div className="form-grid">
            <FormField label="Model" htmlFor="ps-ai-model" error={errors.aiModel}>
              <input id="ps-ai-model" value={aiModel} onChange={(e) => setAiModel(e.target.value)} placeholder="e.g. llava:7b" />
            </FormField>
            <FormField label="System prompt" htmlFor="ps-ai-prompt" hint="Leave empty to use the global default">
              <textarea id="ps-ai-prompt" rows={4} value={aiPrompt} onChange={(e) => setAiPrompt(e.target.value)} />
            </FormField>
          </div>
        )}
      </Card>

      <Card title="Danger zone">
        <p className="small muted">
          Removing a printer stops its worker. Print history is kept unless you purge it.
        </p>
        <label className="checkbox-row" title="Also delete stored history for this printer">
          <input type="checkbox" checked={purgeHistory} onChange={(e) => setPurgeHistory(e.target.checked)} />
          Also purge stored history (jobs, failures, media)
        </label>
        <Button variant="danger" onClick={() => setConfirmRemove(true)} title="Remove this printer">
          Remove printer
        </Button>
      </Card>

      <ConfirmDialog
        open={confirmRemove}
        title="Remove printer?"
        message={
          <>
            Remove <strong>{name}</strong> ({ip}:{port})? {purgeHistory ? 'All stored history will be deleted.' : 'History will be kept.'}
          </>
        }
        confirmLabel="Remove printer"
        danger
        busy={removeBusy}
        onCancel={() => setConfirmRemove(false)}
        onConfirm={() => void remove()}
      />
    </div>
  );
}

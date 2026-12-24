import { useEffect, useState } from 'react';
import { api, ApiError } from '../../api';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { FormField } from '../../components/FormField';
import { Skeleton } from '../../components/Skeleton';
import { FAILURE_CATEGORIES, categoryLabel } from '../../categories';
import { useToast } from '../../toast';
import { validatePausePolicy, validateSensitivity } from '../../validators';
import type { FieldErrors } from '../../validators';
import type { CategoryMode, MonitoringSettings } from '../../types';

const MODES: CategoryMode[] = ['disabled', 'monitor', 'auto_pause'];

interface CatRow {
  mode: CategoryMode;
  sensitivity: number;
}

function defaultRows(): Record<string, CatRow> {
  const out: Record<string, CatRow> = {};
  for (const c of FAILURE_CATEGORIES) out[c] = { mode: 'monitor', sensitivity: 0.5 };
  return out;
}

function fromSettings(s: MonitoringSettings): {
  controlMode: CategoryMode;
  rows: Record<string, CatRow>;
  intervals: { monitor: string; cv: string; ai: string };
  pause: { minConfidence: string; confirmObservations: string; cooldownS: string; verifyTimeoutS: string };
} {
  const rows = defaultRows();
  for (const c of FAILURE_CATEGORIES) {
    const mode = s.categoryModes?.[c];
    const sens = s.categorySensitivity?.[c];
    if (mode && MODES.includes(mode)) rows[c].mode = mode;
    if (typeof sens === 'number' && Number.isFinite(sens)) rows[c].sensitivity = sens;
  }
  return {
    controlMode: s.controlMode,
    rows,
    intervals: {
      monitor: String(s.monitorIntervalS),
      cv: String(s.cvIntervalS),
      ai: String(s.aiIntervalS),
    },
    pause: {
      minConfidence: String(s.pause.minConfidence),
      confirmObservations: String(s.pause.confirmObservations),
      cooldownS: String(s.pause.cooldownS),
      verifyTimeoutS: String(s.pause.verifyTimeoutS),
    },
  };
}

export function MonitoringSettingsPage() {
  const toast = useToast();
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [controlMode, setControlMode] = useState<CategoryMode>('monitor');
  const [rows, setRows] = useState<Record<string, CatRow>>(defaultRows());
  const [intervals, setIntervals] = useState({ monitor: '30', cv: '10', ai: '60' });
  const [pause, setPause] = useState({ minConfidence: '0.7', confirmObservations: '2', cooldownS: '300', verifyTimeoutS: '120' });
  const [aiEnabled, setAiEnabled] = useState(false);
  const [aiModel, setAiModel] = useState('');
  const [aiPrompt, setAiPrompt] = useState('');
  const [errors, setErrors] = useState<FieldErrors>({});
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .getMonitoringSettings()
      .then((s) => {
        if (cancelled) return;
        const f = fromSettings(s);
        setControlMode(f.controlMode);
        setRows(f.rows);
        setIntervals(f.intervals);
        setPause(f.pause);
        setAiEnabled(s.ai?.enabled ?? false);
        setAiModel(s.ai?.model ?? '');
        setAiPrompt(s.ai?.systemPrompt ?? '');
        setLoadError(null);
        setLoaded(true);
      })
      .catch((e) => {
        if (!cancelled) {
          setLoadError(e instanceof ApiError ? e.message : 'Failed to load monitoring settings');
          setLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const save = async () => {
    const errs: FieldErrors = {};
    const pauseNums = {
      minConfidence: Number(pause.minConfidence),
      confirmObservations: Number(pause.confirmObservations),
      cooldownS: Number(pause.cooldownS),
      verifyTimeoutS: Number(pause.verifyTimeoutS),
    };
    Object.assign(errs, Object.fromEntries(Object.entries(validatePausePolicy(pauseNums)).map(([k, v]) => [`pause.${k}`, v])));
    for (const [cat, row] of Object.entries(rows)) {
      const se = validateSensitivity(row.sensitivity);
      if (se) errs[`sens.${cat}`] = se;
    }
    const mi = Number(intervals.monitor);
    const ci = Number(intervals.cv);
    const ai = Number(intervals.ai);
    if (!Number.isFinite(mi) || mi < 5) errs.monitor = 'Must be ≥ 5 s';
    if (!Number.isFinite(ci) || ci < 2) errs.cv = 'Must be ≥ 2 s';
    if (!Number.isFinite(ai) || ai < 10) errs.ai = 'Must be ≥ 10 s';
    if (aiEnabled && !aiModel.trim()) errs.aiModel = 'Model is required when the override is enabled';
    setErrors(errs);
    if (Object.keys(errs).length > 0) {
      toast.error('Please fix the highlighted fields');
      return;
    }
    setBusy(true);
    try {
      await api.putMonitoringSettings({
        controlMode,
        monitorIntervalS: mi,
        cvIntervalS: ci,
        aiIntervalS: ai,
        categoryModes: Object.fromEntries(Object.entries(rows).map(([k, v]) => [k, v.mode])),
        categorySensitivity: Object.fromEntries(Object.entries(rows).map(([k, v]) => [k, v.sensitivity])),
        pause: pauseNums,
        ai: aiEnabled ? { enabled: true, model: aiModel.trim(), systemPrompt: aiPrompt.trim() || null } : null,
      });
      toast.push('success', 'Monitoring settings saved');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to save settings');
    } finally {
      setBusy(false);
    }
  };

  if (!loaded) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>Monitoring settings</h1>
        </div>
        <Skeleton style={{ height: 300 }} />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>Monitoring settings</h1>
        </div>
        <div className="form-error">{loadError}</div>
      </div>
    );
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1>Monitoring settings</h1>
        <Button variant="primary" loading={busy} onClick={() => void save()} title="Save monitoring settings">
          Save changes
        </Button>
      </div>

      <div className="info-note">
        These are the <strong>global defaults</strong> for all printers. Per-printer overrides configured in each
        printer's settings always win.
      </div>

      <Card title="Global mode">
        <div className="form-grid">
          <FormField label="Control mode" htmlFor="ms-mode" hint="Global default applied to printers without an override">
            <select id="ms-mode" value={controlMode} onChange={(e) => setControlMode(e.target.value as CategoryMode)} title="Control mode">
              {MODES.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </FormField>
          <FormField label="Monitor interval (s)" htmlFor="ms-monitor" error={errors.monitor}>
            <input id="ms-monitor" type="number" value={intervals.monitor} onChange={(e) => setIntervals({ ...intervals, monitor: e.target.value })} />
          </FormField>
          <FormField label="CV interval (s)" htmlFor="ms-cv" error={errors.cv}>
            <input id="ms-cv" type="number" value={intervals.cv} onChange={(e) => setIntervals({ ...intervals, cv: e.target.value })} />
          </FormField>
          <FormField label="AI interval (s)" htmlFor="ms-ai" error={errors.ai}>
            <input id="ms-ai" type="number" value={intervals.ai} onChange={(e) => setIntervals({ ...intervals, ai: e.target.value })} />
          </FormField>
        </div>
      </Card>

      <Card title="Per-category modes & sensitivity (global defaults)">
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
              {Object.entries(rows).map(([cat, row]) => (
                <tr key={cat}>
                  <td>{categoryLabel(cat)}</td>
                  <td>
                    <select
                      value={row.mode}
                      aria-label={`Mode for ${cat}`}
                      title={`Mode for ${cat}`}
                      onChange={(e) => setRows((prev) => ({ ...prev, [cat]: { ...prev[cat], mode: e.target.value as CategoryMode } }))}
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
                        onChange={(e) => setRows((prev) => ({ ...prev, [cat]: { ...prev[cat], sensitivity: Number(e.target.value) } }))}
                      />
                      <input
                        type="number"
                        min={0}
                        max={1}
                        step={0.05}
                        value={row.sensitivity}
                        aria-label={`Sensitivity value for ${cat}`}
                        onChange={(e) => setRows((prev) => ({ ...prev, [cat]: { ...prev[cat], sensitivity: Number(e.target.value) } }))}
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

      <Card title="Pause policy (global defaults)">
        <div className="form-grid">
          <FormField label="Min confidence (0–1)" htmlFor="ms-min-conf" error={errors['pause.minConfidence']}>
            <input id="ms-min-conf" type="number" step={0.05} min={0} max={1} value={pause.minConfidence} onChange={(e) => setPause({ ...pause, minConfidence: e.target.value })} />
          </FormField>
          <FormField label="Confirm observations" htmlFor="ms-confirm" error={errors['pause.confirmObservations']}>
            <input id="ms-confirm" type="number" min={1} value={pause.confirmObservations} onChange={(e) => setPause({ ...pause, confirmObservations: e.target.value })} />
          </FormField>
          <FormField label="Cooldown (s)" htmlFor="ms-cooldown" error={errors['pause.cooldownS']}>
            <input id="ms-cooldown" type="number" value={pause.cooldownS} onChange={(e) => setPause({ ...pause, cooldownS: e.target.value })} />
          </FormField>
          <FormField label="Verify timeout (s)" htmlFor="ms-verify" error={errors['pause.verifyTimeoutS']}>
            <input id="ms-verify" type="number" value={pause.verifyTimeoutS} onChange={(e) => setPause({ ...pause, verifyTimeoutS: e.target.value })} />
          </FormField>
        </div>
      </Card>

      <Card title="AI override (global)">
        <label className="checkbox-row" title="Enable AI analysis globally">
          <input type="checkbox" checked={aiEnabled} onChange={(e) => setAiEnabled(e.target.checked)} />
          AI analysis enabled by default
        </label>
        {aiEnabled && (
          <div className="form-grid">
            <FormField label="Model" htmlFor="ms-ai-model" error={errors.aiModel}>
              <input id="ms-ai-model" value={aiModel} onChange={(e) => setAiModel(e.target.value)} placeholder="empty = global AI settings model" />
            </FormField>
            <FormField label="System prompt" htmlFor="ms-ai-prompt">
              <textarea id="ms-ai-prompt" rows={4} value={aiPrompt} onChange={(e) => setAiPrompt(e.target.value)} />
            </FormField>
          </div>
        )}
      </Card>
    </div>
  );
}

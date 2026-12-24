import { useEffect, useState } from 'react';
import { api, ApiError } from '../../api';
import { Badge } from '../../components/Badge';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { FormField } from '../../components/FormField';
import { Skeleton, Spinner } from '../../components/Skeleton';
import { Table } from '../../components/Table';
import { DEFAULT_SYSTEM_PROMPT } from '../../defaults';
import { fmtDateTime, fmtRelative } from '../../format';
import { useToast } from '../../toast';
import { validateAiSettings } from '../../validators';
import type { FieldErrors } from '../../validators';
import type { AISettings, AISettingsTestResult, AIStatRow } from '../../types';

export function AISettingsPage() {
  const toast = useToast();
  const [settings, setSettings] = useState<AISettings | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  // form fields (strings for numeric inputs)
  const [enabled, setEnabled] = useState(false);
  const [endpoint, setEndpoint] = useState('');
  const [apiKeyDraft, setApiKeyDraft] = useState('');
  const [clearApiKey, setClearApiKey] = useState(false);
  const [model, setModel] = useState('');
  const [discoveredModels, setDiscoveredModels] = useState<string[]>([]);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [discovering, setDiscovering] = useState(false);
  const [troubleshootingModel, setTroubleshootingModel] = useState('');
  const [fallbackEndpoint, setFallbackEndpoint] = useState('');
  const [fallbackApiKeyDraft, setFallbackApiKeyDraft] = useState('');
  const [clearFallbackKey, setClearFallbackKey] = useState(false);
  const [fallbackModel, setFallbackModel] = useState('');
  const [timeoutS, setTimeoutS] = useState('60');
  const [temperature, setTemperature] = useState('0.2');
  const [maxTokens, setMaxTokens] = useState('1024');
  const [analysisIntervalS, setAnalysisIntervalS] = useState('60');
  const [pauseConfidence, setPauseConfidence] = useState('0.7');
  const [maxConcurrent, setMaxConcurrent] = useState('2');
  const [systemPrompt, setSystemPrompt] = useState('');

  const [errors, setErrors] = useState<FieldErrors>({});
  const [saveBusy, setSaveBusy] = useState(false);
  const [testResult, setTestResult] = useState<AISettingsTestResult | null>(null);
  const [testBusy, setTestBusy] = useState(false);
  const [stats, setStats] = useState<AIStatRow[] | null>(null);
  const [statsBusy, setStatsBusy] = useState(false);

  const applySettings = (s: AISettings) => {
    setEnabled(s.enabled);
    setEndpoint(s.endpoint);
    setModel(s.model);
    setTroubleshootingModel(s.troubleshootingModel ?? '');
    setFallbackEndpoint(s.fallbackEndpoint ?? '');
    setFallbackModel(s.fallbackModel ?? '');
    setTimeoutS(String(s.timeoutS));
    setTemperature(String(s.temperature));
    setMaxTokens(String(s.maxTokens));
    setAnalysisIntervalS(String(s.analysisIntervalS));
    setPauseConfidence(String(s.pauseConfidence));
    setMaxConcurrent(String(s.maxConcurrent));
    setSystemPrompt(s.systemPrompt ?? DEFAULT_SYSTEM_PROMPT);
  };

  const load = async () => {
    try {
      const s = await api.getAISettings();
      setSettings(s);
      applySettings(s);
      setLoadError(null);
    } catch (e) {
      setLoadError(e instanceof ApiError ? e.message : 'Failed to load AI settings');
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const loadStats = async () => {
    setStatsBusy(true);
    try {
      setStats(await api.aiStats(50));
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to load AI stats');
      setStats([]);
    } finally {
      setStatsBusy(false);
    }
  };

  useEffect(() => {
    void loadStats();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const discover = async () => {
    setDiscovering(true);
    setModelsError(null);
    try {
      const res = await api.listModels();
      if (res.error) setModelsError(res.error);
      setDiscoveredModels(res.models);
      if (res.models.length === 0 && !res.error) setModelsError('Endpoint returned no models');
    } catch (e) {
      setModelsError(e instanceof ApiError ? e.message : 'Model discovery failed');
    } finally {
      setDiscovering(false);
    }
  };

  const save = async () => {
    if (!settings) return;
    const errs = validateAiSettings({
      endpoint,
      model,
      timeoutS: Number(timeoutS),
      temperature: Number(temperature),
      maxTokens: Number(maxTokens),
      analysisIntervalS: Number(analysisIntervalS),
      pauseConfidence: Number(pauseConfidence),
      maxConcurrent: Number(maxConcurrent),
      fallbackEndpoint,
    });
    setErrors(errs);
    if (Object.keys(errs).length > 0) {
      toast.error('Please fix the highlighted fields');
      return;
    }
    setSaveBusy(true);
    try {
      const updated = await api.putAISettings({
        enabled,
        endpoint: endpoint.trim(),
        model: model.trim(),
        troubleshootingModel: troubleshootingModel.trim() || null,
        fallbackEndpoint: fallbackEndpoint.trim() || null,
        fallbackModel: fallbackModel.trim() || null,
        timeoutS: Number(timeoutS),
        temperature: Number(temperature),
        maxTokens: Number(maxTokens),
        analysisIntervalS: Number(analysisIntervalS),
        pauseConfidence: Number(pauseConfidence),
        maxConcurrent: Number(maxConcurrent),
        systemPrompt: systemPrompt.trim() || null,
        ...(apiKeyDraft.trim() ? { apiKey: apiKeyDraft.trim() } : {}),
        ...(clearApiKey ? { apiKeyClear: true } : {}),
        ...(fallbackApiKeyDraft.trim() ? { fallbackApiKey: fallbackApiKeyDraft.trim() } : {}),
        ...(clearFallbackKey ? { fallbackApiKeyClear: true } : {}),
      });
      setSettings(updated);
      applySettings(updated);
      setApiKeyDraft('');
      setClearApiKey(false);
      setFallbackApiKeyDraft('');
      setClearFallbackKey(false);
      toast.push('success', 'AI settings saved');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to save AI settings');
    } finally {
      setSaveBusy(false);
    }
  };

  const test = async () => {
    setTestBusy(true);
    setTestResult(null);
    try {
      // Test the *current form values*, not just the saved ones. Blank API
      // key means "keep the stored key" (omitted); "Unset" sends "" explicitly.
      setTestResult(await api.testAISettings({
        endpoint: endpoint.trim() || undefined,
        apiKey: clearApiKey ? '' : (apiKeyDraft || undefined),
        model: model.trim() || undefined,
      }));
    } catch (e) {
      setTestResult({ ok: false, error: e instanceof ApiError ? e.message : 'Test failed' });
    } finally {
      setTestBusy(false);
    }
  };

  if (loadError) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>AI settings</h1>
        </div>
        <div className="form-error">{loadError}</div>
      </div>
    );
  }

  if (!settings) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>AI settings</h1>
        </div>
        <Skeleton style={{ height: 300 }} />
      </div>
    );
  }

  const health = settings.lastHealth;

  return (
    <div className="page">
      <div className="page-header">
        <h1>AI settings</h1>
        <div className="page-header-right">
          <span className="inline-result" title={health.at != null ? `Last checked ${fmtDateTime(health.at)}` : 'Never checked'}>
            Health:{' '}
            <Badge tone={health.ok ? 'ok' : health.at == null ? 'muted' : 'err'}>
              {health.ok ? 'OK' : health.at == null ? 'unknown' : 'failing'}
            </Badge>
            {health.error && <span className="small text-err"> {health.error}</span>}
            {health.vision === false && (
              <Badge
                tone="warn"
                title="The AI server has no vision encoder, so analysis runs text-only. Restart the AI server with vision (mmproj) enabled to restore image analysis."
              >
                vision off
              </Badge>
            )}
          </span>
          <Button variant="primary" loading={saveBusy} onClick={() => void save()} title="Save AI settings">
            Save changes
          </Button>
        </div>
      </div>

      <Card title="Connection">
        <label className="checkbox-row" title="Enable AI analysis">
          <input type="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
          AI analysis enabled
        </label>
        <div className="form-grid">
          <FormField label="Endpoint (base URL)" htmlFor="ai-endpoint" error={errors.endpoint} hint="OpenAI-compatible, e.g. http://192.168.1.50:8080/v1" required>
            <input id="ai-endpoint" value={endpoint} onChange={(e) => setEndpoint(e.target.value)} placeholder="http://127.0.0.1:8080/v1" />
          </FormField>
          <FormField
            label="API key"
            htmlFor="ai-key"
            hint={settings.apiKeySet ? 'A key is set — leave blank to keep it' : 'No key set'}
          >
            <div className="key-row">
              <input
                id="ai-key"
                type="password"
                value={apiKeyDraft}
                onChange={(e) => setApiKeyDraft(e.target.value)}
                placeholder={settings.apiKeySet ? '•••••••• (set)' : 'sk-…'}
                autoComplete="off"
              />
              {settings.apiKeySet && (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    setClearApiKey(true);
                    setApiKeyDraft('');
                  }}
                  title="Unset the stored API key (applies on save)"
                >
                  Unset
                </Button>
              )}
              {clearApiKey && <Badge tone="warn">will be unset on save</Badge>}
            </div>
          </FormField>
          <FormField label="Model" htmlFor="ai-model" error={errors.model} hint="Pick a discovered model or type any model name" required>
            <div className="model-row">
              <input id="ai-model" value={model} onChange={(e) => setModel(e.target.value)} list="ai-model-list" placeholder="e.g. llava:7b" />
              <datalist id="ai-model-list">
                {discoveredModels.map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
              <Button loading={discovering} onClick={() => void discover()} title="Discover models from the endpoint">
                Discover models
              </Button>
            </div>
            {discoveredModels.length > 0 && (
              <select
                aria-label="Insert discovered model"
                title="Insert a discovered model into the model field"
                value=""
                onChange={(e) => {
                  if (e.target.value) setModel(e.target.value);
                }}
                style={{ marginTop: 6 }}
              >
                <option value="">Insert discovered model…</option>
                {discoveredModels.map((m) => (
                  <option key={m} value={m}>
                    {m}
                  </option>
                ))}
              </select>
            )}
            {modelsError && <div className="field-err">{modelsError}</div>}
          </FormField>
          <FormField label="Troubleshooting model" htmlFor="ai-trouble-model" hint="Used by the assistant / deep-dive analysis; empty = same as main model">
            <input id="ai-trouble-model" value={troubleshootingModel} onChange={(e) => setTroubleshootingModel(e.target.value)} list="ai-model-list" />
          </FormField>
        </div>
        <div className="inline-row">
          <Button loading={testBusy} onClick={() => void test()} title="Test the AI endpoint (models + vision + latency)">
            Test connection
          </Button>
          {testResult && (
            <span className="inline-result" role="status">
              <Badge tone={testResult.ok ? 'ok' : 'err'}>{testResult.ok ? 'OK' : 'Failed'}</Badge>
              {testResult.latencyMs != null && <span className="small muted"> {testResult.latencyMs} ms</span>}
              {testResult.models && <span className="small muted"> {testResult.models.length} models</span>}
              {testResult.visionTest && (
                <Badge tone={testResult.visionTest.ok ? 'ok' : 'warn'} title={testResult.visionTest.detail}>
                  vision {testResult.visionTest.ok ? 'OK' : 'failed'}
                </Badge>
              )}
              {testResult.visionTest?.hint && (
                <span className="small muted"> {testResult.visionTest.hint}</span>
              )}
              {testResult.error && <span className="small text-err"> {testResult.error}</span>}
            </span>
          )}
        </div>
      </Card>

      <Card title="Fallback endpoint">
        <div className="form-grid">
          <FormField label="Fallback endpoint" htmlFor="ai-fallback" error={errors.fallbackEndpoint} hint="Used when the primary endpoint fails">
            <input id="ai-fallback" value={fallbackEndpoint} onChange={(e) => setFallbackEndpoint(e.target.value)} placeholder="optional" />
          </FormField>
          <FormField
            label="Fallback API key"
            htmlFor="ai-fallback-key"
            hint={settings.fallbackApiKeySet ? 'A key is set — leave blank to keep it' : 'No key set'}
          >
            <div className="key-row">
              <input
                id="ai-fallback-key"
                type="password"
                value={fallbackApiKeyDraft}
                onChange={(e) => setFallbackApiKeyDraft(e.target.value)}
                placeholder={settings.fallbackApiKeySet ? '•••••••• (set)' : 'optional'}
                autoComplete="off"
              />
              {settings.fallbackApiKeySet && (
                <Button size="sm" variant="ghost" onClick={() => setClearFallbackKey(true)} title="Unset the fallback API key (applies on save)">
                  Unset
                </Button>
              )}
              {clearFallbackKey && <Badge tone="warn">will be unset on save</Badge>}
            </div>
          </FormField>
          <FormField label="Fallback model" htmlFor="ai-fallback-model">
            <input id="ai-fallback-model" value={fallbackModel} onChange={(e) => setFallbackModel(e.target.value)} placeholder="optional" />
          </FormField>
        </div>
      </Card>

      <Card title="Analysis parameters">
        <div className="form-grid">
          <FormField label="Timeout (s)" htmlFor="ai-timeout" error={errors.timeoutS}>
            <input id="ai-timeout" type="number" value={timeoutS} onChange={(e) => setTimeoutS(e.target.value)} />
          </FormField>
          <FormField label="Temperature" htmlFor="ai-temp" error={errors.temperature} hint="0–2">
            <input id="ai-temp" type="number" step={0.1} min={0} max={2} value={temperature} onChange={(e) => setTemperature(e.target.value)} />
          </FormField>
          <FormField label="Max tokens" htmlFor="ai-maxtokens" error={errors.maxTokens}>
            <input id="ai-maxtokens" type="number" value={maxTokens} onChange={(e) => setMaxTokens(e.target.value)} />
          </FormField>
          <FormField label="Analysis interval (s)" htmlFor="ai-interval" error={errors.analysisIntervalS} hint="How often AI assessments run during prints">
            <input id="ai-interval" type="number" value={analysisIntervalS} onChange={(e) => setAnalysisIntervalS(e.target.value)} />
          </FormField>
          <FormField label="Pause confidence (0–1)" htmlFor="ai-pause-conf" error={errors.pauseConfidence} hint="Global confidence needed before auto-pause">
            <input id="ai-pause-conf" type="number" step={0.05} min={0} max={1} value={pauseConfidence} onChange={(e) => setPauseConfidence(e.target.value)} />
          </FormField>
          <FormField label="Max concurrent analyses" htmlFor="ai-maxconc" error={errors.maxConcurrent}>
            <input id="ai-maxconc" type="number" value={maxConcurrent} onChange={(e) => setMaxConcurrent(e.target.value)} />
          </FormField>
        </div>
        <FormField
          label="System prompt"
          htmlFor="ai-prompt"
          hint="The instruction block sent with every analysis request"
        >
          <textarea id="ai-prompt" rows={10} value={systemPrompt} onChange={(e) => setSystemPrompt(e.target.value)} />
        </FormField>
        <Button variant="ghost" onClick={() => setSystemPrompt(DEFAULT_SYSTEM_PROMPT)} title="Reset the system prompt to the PrintGuard default">
          Reset to default
        </Button>
      </Card>

      <Card
        title="Request stats"
        actions={
          <Button size="sm" loading={statsBusy} onClick={() => void loadStats()} title="Refresh stats">
            Refresh
          </Button>
        }
      >
        {!stats ? (
          <Spinner label="Loading stats" />
        ) : stats.length === 0 ? (
          <div className="small muted">No AI requests recorded yet.</div>
        ) : (
          <Table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Endpoint</th>
                <th>Model</th>
                <th>Result</th>
                <th>Latency</th>
                <th>Prompt tokens</th>
                <th>Completion tokens</th>
              </tr>
            </thead>
            <tbody>
              {stats.map((s, i) => (
                <tr key={i}>
                  <td className="small" title={fmtDateTime(s.at)}>
                    {fmtRelative(s.at)}
                  </td>
                  <td className="break-all small">{s.endpoint}</td>
                  <td>{s.model}</td>
                  <td>
                    <Badge tone={s.ok ? 'ok' : 'err'}>{s.ok ? 'ok' : 'error'}</Badge>
                  </td>
                  <td>{s.latencyMs} ms</td>
                  <td>{s.promptTokens}</td>
                  <td>{s.completionTokens}</td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
      </Card>
    </div>
  );
}

import { useEffect, useState } from 'react';
import { api, ApiError } from '../../api';
import { Button } from '../../components/Button';
import { Card } from '../../components/Card';
import { FormField } from '../../components/FormField';
import { Skeleton } from '../../components/Skeleton';
import { useToast } from '../../toast';
import { validatePasswordChange, validateStorage } from '../../validators';
import type { FieldErrors } from '../../validators';
import type { SystemSettings } from '../../types';

const LOG_LEVELS = ['debug', 'info', 'warning', 'error'];

export function SystemSettingsPage() {
  const toast = useToast();
  const [loaded, setLoaded] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const [current, setCurrent] = useState('');
  const [next, setNext] = useState('');
  const [confirm, setConfirm] = useState('');
  const [pwErrors, setPwErrors] = useState<FieldErrors>({});
  const [pwBusy, setPwBusy] = useState(false);

  const [maxStorageMb, setMaxStorageMb] = useState('10240');
  const [videoRetentionS, setVideoRetentionS] = useState('604800');
  const [bufferS, setBufferS] = useState('300');
  const [timelapseEnabled, setTimelapseEnabled] = useState(true);
  const [dataDir, setDataDir] = useState('');
  const [logLevel, setLogLevel] = useState('info');
  const [storageErrors, setStorageErrors] = useState<FieldErrors>({});
  const [storageBusy, setStorageBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    api
      .getSystemSettings()
      .then((s: SystemSettings) => {
        if (cancelled) return;
        setMaxStorageMb(String(s.storage.maxStorageMb));
        setVideoRetentionS(String(s.storage.videoRetentionS));
        setBufferS(String(s.storage.bufferS));
        setTimelapseEnabled(s.storage.timelapseEnabled);
        setDataDir(s.storage.dataDir);
        setLogLevel(s.logging.level);
        setLoadError(null);
        setLoaded(true);
      })
      .catch((e) => {
        if (!cancelled) {
          setLoadError(e instanceof ApiError ? e.message : 'Failed to load system settings');
          setLoaded(true);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const changePassword = async () => {
    const errs = validatePasswordChange(current, next, confirm);
    setPwErrors(errs);
    if (Object.keys(errs).length > 0) return;
    setPwBusy(true);
    try {
      await api.changePassword(current, next);
      toast.push('success', 'Password changed');
      setCurrent('');
      setNext('');
      setConfirm('');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to change password');
    } finally {
      setPwBusy(false);
    }
  };

  const saveStorage = async () => {
    const errs = validateStorage({
      maxStorageMb: Number(maxStorageMb),
      videoRetentionS: Number(videoRetentionS),
      bufferS: Number(bufferS),
    });
    setStorageErrors(errs);
    if (Object.keys(errs).length > 0) return;
    setStorageBusy(true);
    try {
      await api.putSystemSettings({
        storage: {
          maxStorageMb: Number(maxStorageMb),
          videoRetentionS: Number(videoRetentionS),
          bufferS: Number(bufferS),
          timelapseEnabled,
        },
        logging: { level: logLevel },
      });
      toast.push('success', 'System settings saved');
    } catch (e) {
      toast.error(e instanceof ApiError ? e.message : 'Failed to save system settings');
    } finally {
      setStorageBusy(false);
    }
  };

  if (!loaded) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>System settings</h1>
        </div>
        <Skeleton style={{ height: 260 }} />
      </div>
    );
  }

  if (loadError) {
    return (
      <div className="page">
        <div className="page-header">
          <h1>System settings</h1>
        </div>
        <div className="form-error">{loadError}</div>
      </div>
    );
  }

  return (
    <div className="page">
      <div className="page-header">
        <h1>System settings</h1>
      </div>

      <Card title="Change password">
        <div className="form-grid">
          <FormField label="Current password" htmlFor="sys-cur" error={pwErrors.current} required>
            <input id="sys-cur" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
          </FormField>
          <FormField label="New password" htmlFor="sys-next" error={pwErrors.next} hint="At least 8 characters" required>
            <input id="sys-next" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
          </FormField>
          <FormField label="Confirm new password" htmlFor="sys-confirm" error={pwErrors.confirm} required>
            <input id="sys-confirm" type="password" autoComplete="new-password" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          </FormField>
        </div>
        <Button variant="primary" loading={pwBusy} onClick={() => void changePassword()} title="Change the admin password">
          Change password
        </Button>
      </Card>

      <Card title="Storage">
        {dataDir && (
          <div className="small muted" style={{ marginBottom: 8 }}>
            Data directory: <code>{dataDir}</code> (read-only)
          </div>
        )}
        <div className="form-grid">
          <FormField label="Max storage (MB)" htmlFor="sys-max-storage" error={storageErrors.maxStorageMb} hint="0 or large value = effectively unlimited; old media is cleaned first">
            <input id="sys-max-storage" type="number" value={maxStorageMb} onChange={(e) => setMaxStorageMb(e.target.value)} />
          </FormField>
          <FormField label="Video retention (s)" htmlFor="sys-retention" error={storageErrors.videoRetentionS} hint="How long failure videos / timelapses are kept">
            <input id="sys-retention" type="number" value={videoRetentionS} onChange={(e) => setVideoRetentionS(e.target.value)} />
          </FormField>
          <FormField label="Rolling buffer (s)" htmlFor="sys-buffer" error={storageErrors.bufferS} hint="Pre-roll buffer kept for failure videos">
            <input id="sys-buffer" type="number" value={bufferS} onChange={(e) => setBufferS(e.target.value)} />
          </FormField>
        </div>
        <label className="checkbox-row" title="Record timelapses of prints">
          <input type="checkbox" checked={timelapseEnabled} onChange={(e) => setTimelapseEnabled(e.target.checked)} />
          Timelapse recording enabled
        </label>
        <div className="inline-row">
          <Button variant="primary" loading={storageBusy} onClick={() => void saveStorage()} title="Save storage and logging settings">
            Save storage settings
          </Button>
          <FormField label="Log level" htmlFor="sys-loglevel">
            <select id="sys-loglevel" value={logLevel} onChange={(e) => setLogLevel(e.target.value)} title="Structured log verbosity">
              {LOG_LEVELS.map((l) => (
                <option key={l} value={l}>
                  {l}
                </option>
              ))}
            </select>
          </FormField>
        </div>
      </Card>
    </div>
  );
}

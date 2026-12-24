// Form validation helpers (pure functions, unit-tested).

export type FieldErrors = Record<string, string>;

export function validateIp(ip: string): string | null {
  const v = ip.trim();
  if (!v) return 'IP address is required';
  const parts = v.split('.');
  if (parts.length !== 4) return 'IPv4 address must have 4 octets';
  for (const p of parts) {
    if (!/^\d{1,3}$/.test(p)) return 'IPv4 octets must be digits';
    const n = Number(p);
    if (n < 0 || n > 255) return 'IPv4 octets must be 0-255';
  }
  // Leading zeros like "01" are accepted but unusual; reject only invalid.
  return null;
}

export function validatePort(port: number): string | null {
  if (!Number.isInteger(port)) return 'Port must be a whole number';
  if (port < 1 || port > 65535) return 'Port must be between 1 and 65535';
  return null;
}

export function validatePrinterBasics(v: { name: string; ip: string; port: number }): FieldErrors {
  const errors: FieldErrors = {};
  if (!v.name.trim()) errors.name = 'Name is required';
  const ipErr = validateIp(v.ip);
  if (ipErr) errors.ip = ipErr;
  const portErr = validatePort(v.port);
  if (portErr) errors.port = portErr;
  return errors;
}

export function validateSensitivity(v: number): string | null {
  if (!Number.isFinite(v)) return 'Sensitivity must be a number';
  if (v < 0 || v > 1) return 'Sensitivity must be between 0 and 1';
  return null;
}

export function validatePausePolicy(p: {
  minConfidence: number;
  confirmObservations: number;
  cooldownS: number;
  verifyTimeoutS: number;
}): FieldErrors {
  const errors: FieldErrors = {};
  if (!Number.isFinite(p.minConfidence) || p.minConfidence < 0 || p.minConfidence > 1)
    errors.minConfidence = 'Must be between 0 and 1';
  if (!Number.isInteger(p.confirmObservations) || p.confirmObservations < 1)
    errors.confirmObservations = 'Must be a whole number ≥ 1';
  if (!Number.isFinite(p.cooldownS) || p.cooldownS < 0) errors.cooldownS = 'Must be ≥ 0';
  if (!Number.isFinite(p.verifyTimeoutS) || p.verifyTimeoutS <= 0)
    errors.verifyTimeoutS = 'Must be > 0';
  return errors;
}

export function validateInterval(v: number, min = 1): string | null {
  if (!Number.isFinite(v) || v < min) return `Must be ≥ ${min}`;
  return null;
}

export function validateAiSettings(v: {
  endpoint: string;
  model: string;
  timeoutS: number;
  temperature: number;
  maxTokens: number;
  analysisIntervalS: number;
  pauseConfidence: number;
  maxConcurrent: number;
  fallbackEndpoint: string | null;
}): FieldErrors {
  const errors: FieldErrors = {};
  const ep = v.endpoint.trim();
  if (!ep) errors.endpoint = 'Endpoint is required';
  else if (!/^https?:\/\/.+/i.test(ep)) errors.endpoint = 'Must start with http:// or https://';
  if (!v.model.trim()) errors.model = 'Model is required';
  const t = validateInterval(v.timeoutS, 1);
  if (t) errors.timeoutS = t;
  if (!Number.isFinite(v.temperature) || v.temperature < 0 || v.temperature > 2)
    errors.temperature = 'Must be between 0 and 2';
  const mt = validateInterval(v.maxTokens, 1);
  if (mt) errors.maxTokens = mt;
  const ai = validateInterval(v.analysisIntervalS, 5);
  if (ai) errors.analysisIntervalS = ai;
  if (!Number.isFinite(v.pauseConfidence) || v.pauseConfidence < 0 || v.pauseConfidence > 1)
    errors.pauseConfidence = 'Must be between 0 and 1';
  const mc = validateInterval(v.maxConcurrent, 1);
  if (mc) errors.maxConcurrent = mc;
  if (v.fallbackEndpoint && v.fallbackEndpoint.trim()) {
    if (!/^https?:\/\/.+/i.test(v.fallbackEndpoint.trim()))
      errors.fallbackEndpoint = 'Must start with http:// or https://';
  }
  return errors;
}

export function validatePasswordChange(cur: string, next: string, confirm: string): FieldErrors {
  const errors: FieldErrors = {};
  if (!cur) errors.current = 'Current password is required';
  if (!next) errors.next = 'New password is required';
  else if (next.length < 8) errors.next = 'Must be at least 8 characters';
  if (confirm !== next) errors.confirm = 'Passwords do not match';
  return errors;
}

export function validateStorage(s: {
  maxStorageMb: number;
  videoRetentionS: number;
  bufferS: number;
}): FieldErrors {
  const errors: FieldErrors = {};
  const ms = validateInterval(s.maxStorageMb, 1);
  if (ms) errors.maxStorageMb = ms;
  const vr = validateInterval(s.videoRetentionS, 0);
  if (vr) errors.videoRetentionS = vr;
  const buf = validateInterval(s.bufferS, 1);
  if (buf) errors.bufferS = buf;
  return errors;
}

export function validateMaintenance(v: { name: string; intervalHours: number }): FieldErrors {
  const errors: FieldErrors = {};
  if (!v.name.trim()) errors.name = 'Name is required';
  const ih = validateInterval(v.intervalHours, 0.1);
  if (ih) errors.intervalHours = ih;
  return errors;
}

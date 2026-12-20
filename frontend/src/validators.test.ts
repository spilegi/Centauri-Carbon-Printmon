import { describe, expect, it } from 'vitest';
import {
  validateAiSettings,
  validateIp,
  validateMaintenance,
  validatePasswordChange,
  validatePausePolicy,
  validatePort,
  validatePrinterBasics,
  validateSensitivity,
  validateStorage,
} from './validators';

describe('validateIp', () => {
  it('accepts valid IPv4 addresses', () => {
    expect(validateIp('192.168.1.50')).toBeNull();
    expect(validateIp('10.0.0.1')).toBeNull();
    expect(validateIp(' 255.255.255.255 ')).toBeNull();
  });

  it('rejects invalid addresses', () => {
    expect(validateIp('')).toMatch(/required/i);
    expect(validateIp('192.168.1')).toMatch(/4 octets/i);
    expect(validateIp('256.1.1.1')).toMatch(/0-255/i);
    expect(validateIp('192.168.1.x')).toMatch(/digits/i);
    expect(validateIp('1.2.3.4.5')).toMatch(/4 octets/i);
  });
});

describe('validatePort', () => {
  it('accepts valid ports', () => {
    expect(validatePort(8081)).toBeNull();
    expect(validatePort(1)).toBeNull();
    expect(validatePort(65535)).toBeNull();
  });

  it('rejects invalid ports', () => {
    expect(validatePort(0)).toMatch(/between/i);
    expect(validatePort(70000)).toMatch(/between/i);
    expect(validatePort(80.5)).toMatch(/whole number/i);
    expect(validatePort(Number.NaN)).toMatch(/whole number/i);
  });
});

describe('validatePrinterBasics', () => {
  it('reports all invalid fields', () => {
    const errors = validatePrinterBasics({ name: '  ', ip: 'nope', port: 0 });
    expect(errors.name).toBeTruthy();
    expect(errors.ip).toBeTruthy();
    expect(errors.port).toBeTruthy();
  });

  it('passes valid input', () => {
    const errors = validatePrinterBasics({ name: 'Printer', ip: '192.168.1.5', port: 8081 });
    expect(errors).toEqual({});
  });
});

describe('validateSensitivity', () => {
  it('accepts 0..1', () => {
    expect(validateSensitivity(0)).toBeNull();
    expect(validateSensitivity(0.5)).toBeNull();
    expect(validateSensitivity(1)).toBeNull();
  });

  it('rejects out-of-range values', () => {
    expect(validateSensitivity(1.1)).toMatch(/0 and 1/i);
    expect(validateSensitivity(-0.1)).toMatch(/0 and 1/i);
    expect(validateSensitivity(Number.NaN)).toMatch(/number/i);
  });
});

describe('validatePausePolicy', () => {
  const valid = { minConfidence: 0.7, confirmObservations: 2, cooldownS: 300, verifyTimeoutS: 120 };

  it('accepts a valid policy', () => {
    expect(validatePausePolicy(valid)).toEqual({});
  });

  it('rejects invalid confidence', () => {
    expect(validatePausePolicy({ ...valid, minConfidence: 1.5 }).minConfidence).toBeTruthy();
    expect(validatePausePolicy({ ...valid, minConfidence: -0.1 }).minConfidence).toBeTruthy();
  });

  it('requires at least one confirming observation', () => {
    expect(validatePausePolicy({ ...valid, confirmObservations: 0 }).confirmObservations).toBeTruthy();
    expect(validatePausePolicy({ ...valid, confirmObservations: 1.5 }).confirmObservations).toBeTruthy();
  });

  it('requires positive verify timeout and non-negative cooldown', () => {
    expect(validatePausePolicy({ ...valid, verifyTimeoutS: 0 }).verifyTimeoutS).toBeTruthy();
    expect(validatePausePolicy({ ...valid, cooldownS: -5 }).cooldownS).toBeTruthy();
  });
});

describe('validateAiSettings', () => {
  const valid = {
    endpoint: 'http://192.168.1.50:8080/v1',
    model: 'llava:7b',
    timeoutS: 60,
    temperature: 0.2,
    maxTokens: 1024,
    analysisIntervalS: 60,
    pauseConfidence: 0.7,
    maxConcurrent: 2,
    fallbackEndpoint: null,
  };

  it('accepts valid settings', () => {
    expect(validateAiSettings(valid)).toEqual({});
  });

  it('requires http(s) endpoints', () => {
    expect(validateAiSettings({ ...valid, endpoint: '' }).endpoint).toMatch(/required/i);
    expect(validateAiSettings({ ...valid, endpoint: 'ftp://x/v1' }).endpoint).toMatch(/http/i);
    expect(validateAiSettings({ ...valid, fallbackEndpoint: 'bad-endpoint' }).fallbackEndpoint).toMatch(/http/i);
  });

  it('requires a model', () => {
    expect(validateAiSettings({ ...valid, model: ' ' }).model).toBeTruthy();
  });

  it('validates numeric ranges', () => {
    expect(validateAiSettings({ ...valid, temperature: 3 }).temperature).toBeTruthy();
    expect(validateAiSettings({ ...valid, temperature: -0.1 }).temperature).toBeTruthy();
    expect(validateAiSettings({ ...valid, pauseConfidence: 1.2 }).pauseConfidence).toBeTruthy();
    expect(validateAiSettings({ ...valid, timeoutS: 0 }).timeoutS).toBeTruthy();
    expect(validateAiSettings({ ...valid, maxTokens: 0 }).maxTokens).toBeTruthy();
    expect(validateAiSettings({ ...valid, analysisIntervalS: 1 }).analysisIntervalS).toBeTruthy();
    expect(validateAiSettings({ ...valid, maxConcurrent: 0 }).maxConcurrent).toBeTruthy();
  });
});

describe('validatePasswordChange', () => {
  it('accepts a valid change', () => {
    expect(validatePasswordChange('old-pass', 'new-pass-123', 'new-pass-123')).toEqual({});
  });

  it('requires current password and long enough new password', () => {
    expect(validatePasswordChange('', 'new-pass-123', 'new-pass-123').current).toBeTruthy();
    expect(validatePasswordChange('old', 'short', 'short').next).toMatch(/8 characters/i);
  });

  it('requires confirmation to match', () => {
    expect(validatePasswordChange('old', 'new-pass-123', 'mismatch').confirm).toMatch(/do not match/i);
  });
});

describe('validateStorage', () => {
  const valid = { maxStorageMb: 10240, videoRetentionS: 604800, bufferS: 300 };

  it('accepts valid values', () => {
    expect(validateStorage(valid)).toEqual({});
  });

  it('rejects invalid values', () => {
    expect(validateStorage({ ...valid, maxStorageMb: 0 }).maxStorageMb).toBeTruthy();
    expect(validateStorage({ ...valid, bufferS: -1 }).bufferS).toBeTruthy();
    expect(validateStorage({ ...valid, videoRetentionS: Number.NaN }).videoRetentionS).toBeTruthy();
  });
});

describe('validateMaintenance', () => {
  it('requires a name and positive interval', () => {
    expect(validateMaintenance({ name: '', intervalHours: 168 }).name).toBeTruthy();
    expect(validateMaintenance({ name: 'Clean', intervalHours: 0 }).intervalHours).toBeTruthy();
    expect(validateMaintenance({ name: 'Clean', intervalHours: 168 })).toEqual({});
  });
});

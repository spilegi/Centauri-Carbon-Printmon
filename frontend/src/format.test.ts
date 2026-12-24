import { describe, expect, it } from 'vitest';
import { clamp, etaString, fmtDuration, fmtProgress, fmtRelative, fmtTemp } from './format';

describe('fmtProgress', () => {
  it('formats normal values', () => {
    expect(fmtProgress(42.4)).toBe('42%');
    expect(fmtProgress(0)).toBe('0%');
    expect(fmtProgress(100)).toBe('100%');
  });

  it('clamps out-of-range values', () => {
    expect(fmtProgress(150)).toBe('100%');
    expect(fmtProgress(-5)).toBe('0%');
  });

  it('returns an em dash for missing values', () => {
    expect(fmtProgress(null)).toBe('—');
    expect(fmtProgress(undefined)).toBe('—');
    expect(fmtProgress(Number.NaN)).toBe('—');
  });
});

describe('fmtDuration', () => {
  it('formats seconds', () => {
    expect(fmtDuration(45)).toBe('45s');
  });

  it('formats minutes', () => {
    expect(fmtDuration(10 * 60)).toBe('10m');
    expect(fmtDuration(3599)).toBe('59m');
  });

  it('formats hours with remaining minutes', () => {
    expect(fmtDuration(3600)).toBe('1h');
    expect(fmtDuration(5400)).toBe('1h 30m');
  });

  it('formats days', () => {
    expect(fmtDuration(86400)).toBe('1d');
    expect(fmtDuration(90000)).toBe('1d 1h');
  });

  it('returns an em dash for invalid values', () => {
    expect(fmtDuration(null)).toBe('—');
    expect(fmtDuration(-1)).toBe('—');
    expect(fmtDuration(Number.POSITIVE_INFINITY)).toBe('—');
  });
});

describe('fmtRelative', () => {
  const now = 1_700_000_000_000;
  it('formats recent timestamps', () => {
    expect(fmtRelative(Math.floor(now / 1000) - 3, now)).toBe('just now');
    expect(fmtRelative(Math.floor(now / 1000) - 30, now)).toBe('30s ago');
    expect(fmtRelative(Math.floor(now / 1000) - 600, now)).toBe('10m ago');
    expect(fmtRelative(Math.floor(now / 1000) - 7200, now)).toBe('2h ago');
    expect(fmtRelative(Math.floor(now / 1000) - 172800, now)).toBe('2d ago');
  });

  it('returns an em dash for null', () => {
    expect(fmtRelative(null, now)).toBe('—');
  });
});

describe('fmtTemp', () => {
  it('includes target when present', () => {
    expect(fmtTemp(199.6, 200)).toBe('200°/200°');
    expect(fmtTemp(60, 60)).toBe('60°/60°');
  });

  it('omits zero/absent targets', () => {
    expect(fmtTemp(25, 0)).toBe('25°');
    expect(fmtTemp(25, null)).toBe('25°');
    expect(fmtTemp(null)).toBe('—');
  });
});

describe('etaString', () => {
  it('computes remaining time', () => {
    expect(etaString(600, 3600)).toBe('50m');
  });

  it('returns em dash when finished or unknown', () => {
    expect(etaString(3600, 3600)).toBe('—');
    expect(etaString(null, 3600)).toBe('—');
    expect(etaString(600, null)).toBe('—');
  });
});

describe('clamp', () => {
  it('clamps to bounds', () => {
    expect(clamp(5, 0, 10)).toBe(5);
    expect(clamp(-5, 0, 10)).toBe(0);
    expect(clamp(15, 0, 10)).toBe(10);
  });
});

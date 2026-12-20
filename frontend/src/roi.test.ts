import { describe, expect, it } from 'vitest';
import { contractToRect, fromNormalizedRect, rectsEqual, rectToContract, toNormalizedRect } from './roi';
import type { NormRect } from './roi';

describe('ROI normalization math', () => {
  it('normalizes a pixel rect against image size', () => {
    const r = toNormalizedRect({ x: 50, y: 100, w: 200, h: 100 }, 400, 200);
    expect(r).toEqual({ x: 0.125, y: 0.5, w: 0.5, h: 0.5 });
  });

  it('handles drags in any direction (negative w/h)', () => {
    const r = toNormalizedRect({ x: 300, y: 200, w: -100, h: -100 }, 400, 200);
    expect(r).toEqual({ x: 0.5, y: 0.5, w: 0.25, h: 0.5 });
  });

  it('clamps rectangles that extend beyond the image', () => {
    const r = toNormalizedRect({ x: -50, y: -50, w: 500, h: 400 }, 400, 200);
    expect(r).toEqual({ x: 0, y: 0, w: 1, h: 1 });
  });

  it('returns null for empty or degenerate rects', () => {
    expect(toNormalizedRect({ x: 10, y: 10, w: 0, h: 50 }, 400, 200)).toBeNull();
    expect(toNormalizedRect({ x: 10, y: 10, w: 50, h: 0 }, 400, 200)).toBeNull();
    expect(toNormalizedRect({ x: 500, y: 10, w: 50, h: 50 }, 400, 200)).toBeNull(); // fully outside
  });

  it('returns null for invalid image sizes', () => {
    expect(toNormalizedRect({ x: 1, y: 1, w: 10, h: 10 }, 0, 200)).toBeNull();
    expect(toNormalizedRect({ x: 1, y: 1, w: 10, h: 10 }, 400, -1)).toBeNull();
  });

  it('round-trips through the contract number[][] format', () => {
    const original: NormRect = { x: 0.1, y: 0.2, w: 0.3, h: 0.4 };
    const contract = rectToContract(original);
    expect(contract).toEqual([0.1, 0.2, 0.3, 0.4]);
    expect(contractToRect(contract)).toEqual(original);
    expect(rectsEqual(contractToRect(contract) as NormRect, original)).toBe(true);
  });

  it('rejects malformed contract values', () => {
    expect(contractToRect([0.1, 0.2, 0.3])).toBeNull();
    expect(contractToRect([0.1, 0.2, 0.3, 0.4, 0.5])).toBeNull();
    expect(contractToRect(['a', 0.2, 0.3, 0.4])).toBeNull();
    expect(contractToRect([0.1, 0.2, 0, 0.4])).toBeNull(); // zero width
    expect(contractToRect(null)).toBeNull();
    expect(contractToRect('nope')).toBeNull();
  });

  it('converts back to pixels', () => {
    const px = fromNormalizedRect({ x: 0.25, y: 0.5, w: 0.5, h: 0.25 }, 400, 200);
    expect(px).toEqual({ x: 100, y: 100, w: 200, h: 50 });
  });

  it('clamps parsed contract values into 0..1', () => {
    const r = contractToRect([-0.5, 2, 3, 0.5]);
    expect(r).toEqual({ x: 0, y: 1, w: 1, h: 0.5 });
  });
});

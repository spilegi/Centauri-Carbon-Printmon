// ROI editor math: pixel rectangles <-> normalized [x,y,w,h] (0..1) relative
// to the snapshot image dimensions. Pure functions, unit-tested.

export interface NormRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface PxRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export function clamp01(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.min(1, Math.max(0, v));
}

const ROUND_DIGITS = 4;

function round4(v: number): number {
  const f = 10 ** ROUND_DIGITS;
  return Math.round(v * f) / f;
}

/**
 * Convert a pixel rectangle (possibly dragged in any direction, so w/h may be
 * negative) to normalized [x,y,w,h] in 0..1, clamped to the image bounds.
 * Returns null when the rectangle is empty or the image size is invalid.
 */
export function toNormalizedRect(px: PxRect, imgW: number, imgH: number): NormRect | null {
  if (imgW <= 0 || imgH <= 0) return null;
  const x1 = Math.min(px.x, px.x + px.w);
  const y1 = Math.min(px.y, px.y + px.h);
  const x2 = Math.max(px.x, px.x + px.w);
  const y2 = Math.max(px.y, px.y + px.h);
  const nx = clamp01(x1 / imgW);
  const ny = clamp01(y1 / imgH);
  const nx2 = clamp01(x2 / imgW);
  const ny2 = clamp01(y2 / imgH);
  const w = nx2 - nx;
  const h = ny2 - ny;
  if (w <= 0 || h <= 0) return null;
  return { x: round4(nx), y: round4(ny), w: round4(w), h: round4(h) };
}

/** Convert a normalized rectangle back to pixel coordinates. */
export function fromNormalizedRect(r: NormRect, imgW: number, imgH: number): PxRect {
  return { x: r.x * imgW, y: r.y * imgH, w: r.w * imgW, h: r.h * imgH };
}

/** Serialize a normalized rect to the contract's number[][] shape. */
export function rectToContract(r: NormRect): number[] {
  return [r.x, r.y, r.w, r.h];
}

/** Parse a contract number[] back to a NormRect, or null if malformed. */
export function contractToRect(v: unknown): NormRect | null {
  if (!Array.isArray(v) || v.length !== 4) return null;
  const [x, y, w, h] = v as number[];
  if (![x, y, w, h].every((n) => typeof n === 'number' && Number.isFinite(n))) return null;
  if (w <= 0 || h <= 0) return null;
  return { x: clamp01(x), y: clamp01(y), w: clamp01(w), h: clamp01(h) };
}

export function rectsEqual(a: NormRect, b: NormRect): boolean {
  return a.x === b.x && a.y === b.y && a.w === b.w && a.h === b.h;
}

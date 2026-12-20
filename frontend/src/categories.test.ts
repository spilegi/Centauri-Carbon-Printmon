import { describe, expect, it } from 'vitest';
import { FAILURE_CATEGORIES, categoryLabel, humanizeCategory, isKnownCategory } from './categories';

describe('failure categories', () => {
  it('has all 15 canonical categories', () => {
    expect(FAILURE_CATEGORIES).toHaveLength(15);
    expect(FAILURE_CATEGORIES).toContain('extrusion_failure');
    expect(FAILURE_CATEGORIES).toContain('midair_printing');
    expect(FAILURE_CATEGORIES).toContain('camera_unavailable');
    expect(FAILURE_CATEGORIES).toContain('unknown');
  });

  it('labels every canonical category with a non-empty human string', () => {
    for (const cat of FAILURE_CATEGORIES) {
      const label = categoryLabel(cat);
      expect(label.length, `label for ${cat}`).toBeGreaterThan(0);
      expect(label).not.toBe(cat); // labels must be humanized, not raw ids
      expect(label).not.toContain('_');
    }
  });

  it('falls back to a humanized name for unknown categories', () => {
    expect(categoryLabel('some_new_weird_thing')).toBe('Some new weird thing');
    expect(humanizeCategory('blob_detection')).toBe('Blob detection');
  });

  it('handles null/empty input', () => {
    expect(categoryLabel(null)).toBe('Unknown');
    expect(categoryLabel(undefined)).toBe('Unknown');
    expect(categoryLabel('')).toBe('Unknown');
  });

  it('recognizes known categories', () => {
    expect(isKnownCategory('spaghetti')).toBe(true);
    expect(isKnownCategory('not_a_category')).toBe(false);
  });
});

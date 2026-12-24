// Canonical failure category ids (docs/API.md) + display labels.

export const FAILURE_CATEGORIES = [
  'extrusion_failure',
  'partial_extrusion',
  'clog',
  'midair_printing',
  'spaghetti',
  'detachment',
  'warping',
  'layer_shift',
  'first_layer',
  'no_progress',
  'temperature',
  'camera_frozen',
  'camera_unavailable',
  'connectivity',
  'unknown',
] as const;

export type FailureCategory = (typeof FAILURE_CATEGORIES)[number];

const LABELS: Record<string, string> = {
  extrusion_failure: 'Extrusion failure',
  partial_extrusion: 'Partial extrusion',
  clog: 'Clog',
  midair_printing: 'Mid-air printing',
  spaghetti: 'Spaghetti',
  detachment: 'Detachment',
  warping: 'Warping',
  layer_shift: 'Layer shift',
  first_layer: 'First layer',
  no_progress: 'No progress',
  temperature: 'Temperature',
  camera_frozen: 'Camera frozen',
  camera_unavailable: 'Camera unavailable',
  connectivity: 'Connectivity',
  unknown: 'Unknown',
};

export function humanizeCategory(id: string): string {
  const words = id.replace(/[_-]+/g, ' ').trim();
  if (!words) return 'Unknown';
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function categoryLabel(id: string | null | undefined): string {
  if (!id) return 'Unknown';
  return LABELS[id] ?? humanizeCategory(id);
}

export function isKnownCategory(id: string): id is FailureCategory {
  return (FAILURE_CATEGORIES as readonly string[]).includes(id);
}

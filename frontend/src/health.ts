// Derived UI helpers: tone/color mapping for printer states.
import type { PrinterStatus } from './types';
import { categoryLabel } from './categories';

export type Tone = 'ok' | 'warn' | 'err' | 'muted' | 'info';

export function connectionTone(status?: PrinterStatus): Tone {
  if (!status) return 'muted';
  return status.connected ? 'ok' : 'err';
}

export function machineStateTone(state: string): Tone {
  switch (state) {
    case 'printing':
      return 'ok';
    case 'idle':
      return 'muted';
    case 'offline':
      return 'err';
    case 'calibrating':
    case 'testing':
    case 'transferring':
      return 'info';
    default:
      return 'muted';
  }
}

export function printStateTone(state: string): Tone {
  switch (state) {
    case 'printing':
      return 'ok';
    case 'pausing':
    case 'resuming':
    case 'stopping':
    case 'preheating':
    case 'homing':
    case 'checking':
      return 'info';
    case 'paused':
      return 'warn';
    case 'error':
      return 'err';
    case 'complete':
      return 'ok';
    default:
      return 'muted';
  }
}

export function monitoringTone(state: string): Tone {
  switch (state) {
    case 'monitoring':
      return 'ok';
    case 'investigating':
    case 'response':
    case 'baseline':
      return 'warn';
    case 'degraded':
      return 'err';
    case 'disabled':
    case 'standby':
      return 'muted';
    default:
      return 'muted';
  }
}

export function verdictTone(verdict: string | null | undefined): Tone {
  switch (verdict) {
    case 'normal':
      return 'ok';
    case 'suspected_failure':
      return 'warn';
    case 'confirmed_failure':
      return 'err';
    default:
      return 'muted';
  }
}

export interface HealthSummary {
  tone: Tone;
  label: string;
}

/** Overall print-health indicator derived from status.
 *
 * Defensive against partial status objects: sub-objects (print/monitoring/
 * degraded) are optional here so a malformed frame can never blank the UI.
 */
export function printHealth(status?: PrinterStatus): HealthSummary {
  if (!status) return { tone: 'muted', label: 'No data' };
  if (!status.connected) return { tone: 'err', label: 'Disconnected' };
  const print = status.print;
  const monitoring = status.monitoring;
  if (print?.state === 'error')
    return { tone: 'err', label: print.errorReason ? `Error: ${print.errorReason}` : 'Print error' };
  if (monitoring?.activeFailure)
    return { tone: 'err', label: categoryLabel(monitoring.activeFailure) };
  if ((status.degraded?.length ?? 0) > 0)
    return { tone: 'warn', label: `Degraded: ${status.degraded.join(', ')}` };
  if (monitoring?.state === 'investigating' || monitoring?.state === 'response')
    return { tone: 'warn', label: 'Investigating' };
  if (monitoring?.state === 'baseline') return { tone: 'warn', label: 'Baselining' };
  if (print?.state === 'printing') return { tone: 'ok', label: 'Healthy' };
  if (print?.state === 'paused') return { tone: 'warn', label: 'Paused' };
  return { tone: 'muted', label: status.machineState === 'idle' ? 'Idle' : status.machineState };
}

export function severityTone(v: number): Tone {
  if (v >= 0.7) return 'err';
  if (v >= 0.4) return 'warn';
  return 'ok';
}

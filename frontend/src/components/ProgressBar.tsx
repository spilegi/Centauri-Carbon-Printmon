import { clamp } from '../format';

export function ProgressBar({
  value,
  tone,
  label,
}: {
  value: number | null;
  tone?: 'ok' | 'warn' | 'err';
  label?: string;
}) {
  if (value == null) {
    return (
      <div className="progress" title={label}>
        <div className="progress-bar progress-bar-muted" style={{ width: '100%' }} />
      </div>
    );
  }
  const v = clamp(value, 0, 100);
  const t = tone ?? (v >= 100 ? 'ok' : 'ok');
  return (
    <div className="progress" role="progressbar" aria-valuenow={Math.round(v)} aria-valuemin={0} aria-valuemax={100} title={label}>
      <div className={`progress-bar progress-bar-${t}`} style={{ width: `${v}%` }} />
    </div>
  );
}

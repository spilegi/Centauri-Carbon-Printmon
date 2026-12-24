import type { CSSProperties } from 'react';

export function Skeleton({ className, style }: { className?: string; style?: CSSProperties }) {
  return <div className={['skeleton', className ?? ''].filter(Boolean).join(' ')} style={style} aria-hidden="true" />;
}

export function SkeletonCard() {
  return (
    <div className="card">
      <div className="card-body">
        <Skeleton style={{ height: 20, width: '40%', marginBottom: 12 }} />
        <Skeleton style={{ height: 120, marginBottom: 12 }} />
        <Skeleton style={{ height: 14, width: '70%', marginBottom: 8 }} />
        <Skeleton style={{ height: 14, width: '50%' }} />
      </div>
    </div>
  );
}

export function Spinner({ label }: { label?: string }) {
  return <span className="spinner" role="status" aria-label={label ?? 'Loading'} />;
}

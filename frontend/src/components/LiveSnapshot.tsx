import { useEffect, useState } from 'react';
import { api } from '../api';

/**
 * Snapshot preview image that refreshes on an interval (default 3s).
 * Pauses while the tab is hidden; shows a placeholder on error.
 */
export function LiveSnapshot({
  printerId,
  alt,
  intervalMs = 3000,
  className,
}: {
  printerId: string;
  alt: string;
  intervalMs?: number;
  className?: string;
}) {
  const [nonce, setNonce] = useState(0);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const t = window.setInterval(() => {
      if (!document.hidden) setNonce((n) => n + 1);
    }, intervalMs);
    return () => window.clearInterval(t);
  }, [intervalMs]);

  return (
    <div className={['snapshot', className ?? ''].filter(Boolean).join(' ')}>
      {failed ? (
        <div className="snapshot-placeholder" title="Snapshot unavailable">
          No preview
        </div>
      ) : (
        <img
          src={`${api.snapshotUrl(printerId)}?t=${nonce}`}
          alt={alt}
          loading="lazy"
          onLoad={() => setFailed(false)}
          onError={() => setFailed(true)}
        />
      )}
    </div>
  );
}

import { useEffect, useState } from 'react';
import { LiveSnapshot } from '../../components/LiveSnapshot';

/**
 * MJPEG live view with error fallback to snapshot polling.
 */
export function LiveView({ printerId, streamUrl }: { printerId: string; streamUrl: string }) {
  const [mode, setMode] = useState<'stream' | 'snapshot'>('stream');
  const [streamError, setStreamError] = useState(false);

  useEffect(() => {
    setMode('stream');
    setStreamError(false);
  }, [printerId]);

  return (
    <div className="live-view">
      <div className="live-view-head">
        <span className="live-view-title">Live view</span>
        <div className="live-view-toggle" role="group" aria-label="View mode">
          <button
            type="button"
            className={`btn btn-sm ${mode === 'stream' ? 'btn-primary' : 'btn-ghost'}`}
            onClick={() => {
              setMode('stream');
              setStreamError(false);
            }}
            title="MJPEG stream"
          >
            Stream
          </button>
          <button
            type="button"
            className={`btn btn-sm ${mode === 'snapshot' ? 'btn-primary' : 'btn-ghost'}`}
            onClick={() => setMode('snapshot')}
            title="Snapshot polling"
          >
            Snapshot
          </button>
        </div>
      </div>
      <div className="live-view-frame">
        {mode === 'stream' && !streamError ? (
          <img
            src={streamUrl}
            alt="Printer live stream"
            onError={() => {
              setStreamError(true);
              setMode('snapshot');
            }}
          />
        ) : (
          <LiveSnapshot printerId={printerId} alt="Printer snapshot" intervalMs={2000} />
        )}
      </div>
      {streamError && mode === 'snapshot' && (
        <div className="small muted">Stream unavailable — showing snapshots instead.</div>
      )}
    </div>
  );
}

import { useCallback, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { Button } from './Button';
import { fromNormalizedRect, toNormalizedRect } from '../roi';
import type { NormRect, PxRect } from '../roi';

const MIN_PX = 6;

/**
 * Click-drag rectangle editor over a snapshot image. Stores normalized
 * [x,y,w,h] rects (0..1 relative to the image) per the API contract.
 */
export function RoiEditor({
  imageUrl,
  rects,
  onChange,
}: {
  imageUrl: string;
  rects: NormRect[];
  onChange: (rects: NormRect[]) => void;
}) {
  const containerRef = useRef<HTMLDivElement>(null);
  const [imgSize, setImgSize] = useState<{ w: number; h: number } | null>(null);
  const [draft, setDraft] = useState<PxRect | null>(null);
  const [selected, setSelected] = useState<number | null>(null);
  const startRef = useRef<{ x: number; y: number } | null>(null);

  const relPos = useCallback((e: ReactPointerEvent): { x: number; y: number } | null => {
    const el = containerRef.current;
    if (!el) return null;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return null;
    return {
      x: Math.min(Math.max(e.clientX - r.left, 0), r.width),
      y: Math.min(Math.max(e.clientY - r.top, 0), r.height),
    };
  }, []);

  const onPointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    const p = relPos(e);
    if (!p) return;
    e.preventDefault();
    startRef.current = p;
    setDraft({ x: p.x, y: p.y, w: 0, h: 0 });
    (e.currentTarget as HTMLDivElement).setPointerCapture(e.pointerId);
  };

  const onPointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    const start = startRef.current;
    if (!start) return;
    const p = relPos(e);
    if (!p) return;
    setDraft({ x: start.x, y: start.y, w: p.x - start.x, h: p.y - start.y });
  };

  const onPointerUp = () => {
    const d = draft;
    startRef.current = null;
    setDraft(null);
    if (!d || !imgSize) return;
    if (Math.abs(d.w) < MIN_PX || Math.abs(d.h) < MIN_PX) return; // ignore clicks/tiny drags
    const norm = toNormalizedRect(d, imgSize.w, imgSize.h);
    if (!norm) return;
    onChange([...rects, norm]);
    setSelected(rects.length);
  };

  const removeSelected = () => {
    if (selected == null) return;
    onChange(rects.filter((_, i) => i !== selected));
    setSelected(null);
  };

  return (
    <div className="roi-editor">
      <div
        className="roi-canvas"
        ref={containerRef}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        title="Click and drag to draw a ROI rectangle over the build plate"
      >
        <img
          src={imageUrl}
          alt="Calibration snapshot"
          onLoad={(e) => {
            const img = e.currentTarget;
            if (img.naturalWidth > 0 && img.naturalHeight > 0) {
              setImgSize({ w: img.naturalWidth, h: img.naturalHeight });
            }
          }}
          onError={() => setImgSize(null)}
        />
        {rects.map((r, i) => {
          const px = imgSize ? fromNormalizedRect(r, imgSize.w, imgSize.h) : null;
          if (!px || !imgSize) return null;
          const style = {
            left: `${(px.x / imgSize.w) * 100}%`,
            top: `${(px.y / imgSize.h) * 100}%`,
            width: `${(px.w / imgSize.w) * 100}%`,
            height: `${(px.h / imgSize.h) * 100}%`,
          };
          return (
            <div
              key={i}
              className={['roi-rect', selected === i ? 'roi-rect-selected' : ''].filter(Boolean).join(' ')}
              style={style}
              onClick={(e) => {
                e.stopPropagation();
                setSelected(selected === i ? null : i);
              }}
              title={`ROI ${i + 1}: [${r.x}, ${r.y}, ${r.w}, ${r.h}] — click to select`}
            />
          );
        })}
        {draft && imgSize && (
          <div
            className="roi-rect roi-rect-draft"
            style={{
              left: `${(Math.min(draft.x, draft.x + draft.w) / imgSize.w) * 100}%`,
              top: `${(Math.min(draft.y, draft.y + draft.h) / imgSize.h) * 100}%`,
              width: `${(Math.abs(draft.w) / imgSize.w) * 100}%`,
              height: `${(Math.abs(draft.h) / imgSize.h) * 100}%`,
            }}
          />
        )}
      </div>
      <div className="roi-actions">
        <span className="small muted">
          {rects.length} region{rects.length === 1 ? '' : 's'} — drag on the image to add, click a region to select
        </span>
        <Button size="sm" onClick={removeSelected} disabled={selected == null} title="Delete selected ROI">
          Delete selected
        </Button>
        <Button size="sm" onClick={() => { onChange([]); setSelected(null); }} disabled={rects.length === 0} title="Clear all ROIs">
          Clear all
        </Button>
      </div>
    </div>
  );
}

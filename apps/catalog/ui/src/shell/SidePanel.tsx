import { useLayoutEffect, useRef, useState, type ReactNode } from "react";

const WIDTH_KEY = "catalog.sidePanelWidth";
const readWidth = () => {
  try {
    const width = Number(localStorage.getItem(WIDTH_KEY));
    if (Number.isFinite(width) && width > 0) return width;
  } catch { /* Use the default when browser storage is unavailable. */ }
};

function bounds(panel: HTMLElement) {
  const styles = getComputedStyle(panel);
  const px = (token: string) => parseFloat(styles.getPropertyValue(token));
  const available = Math.max(0, panel.parentElement!.clientWidth - px("--main-reserve"));
  return {
    min: Math.min(px("--panel-min"), available),
    max: Math.min(px("--panel-max"), available),
    initial: px("--panel-width"),
  };
}

/** The assistant and inspector share a width. A narrower window only limits what we show,
 * so widening it again restores the reader's preference. */
export function SidePanel({ hidden, onClose, children }: { hidden: boolean; onClose: () => void; children: ReactNode }) {
  const panel = useRef<HTMLElement>(null);
  const [limits, setLimits] = useState({ min: 0, max: 0, initial: 0 });
  const [preferred, setPreferred] = useState(readWidth);
  const [drag, setDrag] = useState<{ id: number; x: number; start: number; width: number } | null>(null);
  useLayoutEffect(() => {
    const element = panel.current!;
    const measure = () => setLimits(bounds(element));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element.parentElement!);
    return () => observer.disconnect();
  }, []);

  const clamp = (width: number) => Math.max(limits.min, Math.min(limits.max, Math.round(width)));
  const width = clamp(drag?.width ?? preferred ?? limits.initial);
  const save = (value: number) => {
    const next = clamp(value);
    setPreferred(next);
    try { localStorage.setItem(WIDTH_KEY, String(next)); } catch { /* Remember it for this visit. */ }
  };
  return <aside ref={panel} id="catalog-side-panel" className="right" aria-label="Catalog side panel"
    hidden={hidden} style={{ width: width || undefined }} onKeyDown={event => {
      if (event.key === "Escape" && !event.defaultPrevented) onClose();
    }}>
    {limits.max > limits.min && <div role="separator" tabIndex={0} className="panel-resizer"
      aria-label="Resize side panel" aria-controls="catalog-side-panel" aria-orientation="vertical"
      aria-valuemin={limits.min} aria-valuemax={limits.max} aria-valuenow={width} aria-valuetext={`${width} pixels`}
      title="Drag or use the arrow keys to resize. Double-click or press Enter to reset."
      onPointerDown={event => {
        if (!event.isPrimary || event.button !== 0) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        setDrag({ id: event.pointerId, x: event.clientX, start: width, width });
      }}
      onPointerMove={event => {
        if (drag?.id === event.pointerId) setDrag({ ...drag, width: drag.start + drag.x - event.clientX });
      }}
      onPointerUp={event => {
        if (drag?.id !== event.pointerId) return;
        if (event.clientX !== drag.x) save(drag.start + drag.x - event.clientX);
        setDrag(null);
      }}
      onLostPointerCapture={() => setDrag(null)}
      onDoubleClick={() => save(limits.initial)}
      onKeyDown={event => {
        switch (event.key) {
          case "ArrowLeft": save(width + 16); break;
          case "ArrowRight": save(width - 16); break;
          case "Home": save(limits.min); break;
          case "End": save(limits.max); break;
          case "Enter": save(limits.initial); break;
          default: return;
        }
        event.preventDefault();
      }} />}
    {children}
  </aside>;
}

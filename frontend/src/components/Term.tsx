import { useId, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { define } from "../glossary";

/** A term with its meaning on hover or keyboard focus. The tip is placed
 * with fixed positioning in a portal, so scrolling tables don't clip it.
 * Without a glossary entry (and no `tip`) it renders the text unchanged. */
export function Term({ children, k, tip, focusable = true }: {
  children: ReactNode; k?: string; tip?: string; focusable?: boolean;
}) {
  const text = tip ?? define(k ?? (typeof children === "string" ? children : ""));
  const id = useId();
  const [at, setAt] = useState<{ x: number; y: number; below: boolean } | null>(null);
  if (!text) return <>{children}</>;
  const show = (el: HTMLElement) => {
    const r = el.getBoundingClientRect();
    const below = r.top < 120;
    setAt({ x: Math.min(Math.max(r.left + r.width / 2, 150), window.innerWidth - 150), y: below ? r.bottom + 6 : r.top - 6, below });
  };
  return (
    <>
      <span
        tabIndex={focusable ? 0 : undefined}
        aria-describedby={at ? id : undefined}
        onMouseEnter={(e) => show(e.currentTarget)}
        onMouseLeave={() => setAt(null)}
        onFocus={(e) => show(e.currentTarget)}
        onBlur={() => setAt(null)}
        className="cursor-help underline decoration-dotted decoration-faint underline-offset-2 outline-none focus-visible:text-accent"
      >
        {children}
      </span>
      {at && createPortal(
        <div
          id={id}
          role="tooltip"
          style={{ left: at.x, top: at.y, transform: `translate(-50%, ${at.below ? "0" : "-100%"})` }}
          className="pointer-events-none fixed z-[1000] max-w-[300px] whitespace-pre-line rounded border border-line bg-raised px-2.5 py-1.5 text-left text-[11.5px] font-normal normal-case leading-snug tracking-normal text-fg shadow-lg"
        >
          {text}
        </div>,
        document.body,
      )}
    </>
  );
}

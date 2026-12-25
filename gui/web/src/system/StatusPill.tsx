import { tip } from "../ui/tip";
import { StatusGlyph } from "./StatusGlyph";
import type { StatusState } from "./statusText";

export type StatusPillProps = {
  state: StatusState;
  /** Short and plain: "Review 6", "Saving · 2 of 3". */
  text: string;
  /** 0 to 1, drawn in the glyph while `running`. */
  progress?: number;
  /** Tighter padding, for a badge inside another control. */
  compact?: boolean;
  /** Why the text reads as it does: the title, and read out after the text. */
  hint?: string;
};

/** A short persistent state: glyph and text. The glyph shape differs per state. */
export function StatusPill({
  state,
  text,
  progress,
  compact,
  hint,
}: StatusPillProps) {
  return (
    <span
      className={`sys-pill${compact ? " sys-pill--compact" : ""}`}
      data-state={state}
      {...tip({ text: hint, drawnOnly: true })}
    >
      <StatusGlyph state={state} progress={progress} size={14} />
      <span className="sys-pill-text">{text}</span>
      {hint ? <span className="sr-only">{`, ${hint}`}</span> : null}
    </span>
  );
}

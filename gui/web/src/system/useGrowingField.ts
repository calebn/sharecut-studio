import { type RefObject, useRef } from "react";
import { useTriggerLayoutEffect } from "../hooks/useTriggerEffect";
import { useResizeObserver } from "../ui";

/** Sets the field's height to its text; collapsing first lets a shorter text shrink it back. */
function fit(field: HTMLTextAreaElement | null): void {
  if (!field) return;
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight}px`;
}

/**
 * Keeps a one-row textarea as tall as its text, so a comment that wraps shows
 * every line instead of scrolling the first one half out of the box. The
 * stylesheet caps the height (`max-block-size`) and scrolls past the cap. It
 * measures again when the text changes or the field's width changes, since a
 * narrower field wraps the same text onto more lines.
 */
export function useGrowingField(
  ref: RefObject<HTMLTextAreaElement | null>,
  value: string,
): void {
  const width = useRef(-1);
  // The text is the trigger: the field's own content is what gets measured.
  useTriggerLayoutEffect(() => fit(ref.current), [value]);
  useResizeObserver(ref, (entries) => {
    const next = entries.at(-1)?.contentRect.width ?? -1;
    if (next === width.current) return;
    width.current = next;
    fit(ref.current);
  });
}

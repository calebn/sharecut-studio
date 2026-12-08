import { type RefObject, useEffect, useRef } from "react";
import { useTriggerLayoutEffect } from "../hooks/useTriggerEffect";
import { useResizeObserver } from "../ui";

/**
 * Sets the field's height to its text. Collapsing first lets a shorter text
 * shrink it back. While it measures, the parent keeps its height, so the list
 * above does not grow and lose its scroll position, and the field hides its
 * scrollbar, so the text is measured at the width it will wrap at.
 */
function fit(field: HTMLTextAreaElement | null): void {
  if (!field) return;
  const box = field.parentElement;
  const hold = box?.style.minHeight ?? "";
  if (box) box.style.minHeight = `${box.offsetHeight}px`;
  const overflow = field.style.overflowY;
  field.style.overflowY = "hidden";
  field.style.height = "auto";
  field.style.height = `${field.scrollHeight}px`;
  field.style.overflowY = overflow;
  if (box) box.style.minHeight = hold;
}

/**
 * Keeps a one-row textarea as tall as its text, so a comment that wraps shows
 * every line instead of scrolling the first one half out of the box. The
 * stylesheet caps the height (`max-block-size`) and scrolls past the cap. It
 * measures again when the text changes, when the field's width changes (a
 * narrower field wraps the same text onto more lines) and when a web font
 * loads (a new line height).
 */
export function useGrowingField(
  ref: RefObject<HTMLTextAreaElement | null>,
  value: string,
): void {
  const width = useRef(-1);
  const frame = useRef(0);
  // The text is the trigger: the field's own content is what gets measured.
  useTriggerLayoutEffect(() => fit(ref.current), [value]);
  // A resize is measured on the next frame: resizing the observed field inside
  // its own observer callback would be a ResizeObserver loop.
  const later = () => {
    cancelAnimationFrame(frame.current);
    frame.current = requestAnimationFrame(() => fit(ref.current));
  };
  useResizeObserver(ref, (entries) => {
    const next = entries.at(-1)?.contentRect.width ?? -1;
    if (next === width.current) return;
    width.current = next;
    later();
  });
  useEffect(() => {
    const fonts = document.fonts;
    const refit = () => fit(ref.current);
    fonts?.addEventListener?.("loadingdone", refit);
    const pending = frame;
    return () => {
      fonts?.removeEventListener?.("loadingdone", refit);
      cancelAnimationFrame(pending.current);
    };
  }, [ref]);
}

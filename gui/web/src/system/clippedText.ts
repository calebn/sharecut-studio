import { type RefObject, useLayoutEffect, useState } from "react";
import { useResizeObserver } from "../ui/useResizeObserver";
import { useStableCallback } from "../utils/useStableCallback";

const SUBPIXEL = 0.02;

export function isTextClipped(element: HTMLElement): boolean {
  if (
    element.scrollWidth > element.clientWidth ||
    element.scrollHeight > element.clientHeight
  )
    return true;
  const range = document.createRange();
  range.selectNodeContents(element);
  return (
    range.getBoundingClientRect().width >
    element.getBoundingClientRect().width + SUBPIXEL
  );
}

export function useClippedText(
  ref: RefObject<HTMLElement | null>,
  text: string,
): boolean {
  const [clipped, setClipped] = useState(false);
  const measure = useStableCallback(() =>
    setClipped(ref.current ? isTextClipped(ref.current) : false),
  );
  useLayoutEffect(() => {
    measure();
  }, [measure, text]);
  useResizeObserver(ref, measure);
  return clipped;
}

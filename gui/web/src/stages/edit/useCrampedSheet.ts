import { useEffect, useState } from "react";
import { isCrampedScreen, viewportRem } from "../../ui/crampedScreen";
import { useResizeObserver } from "../../ui/useResizeObserver";

const SHORT_REM = 40;

/** A short screen opens the sheet full: the half detent leaves the form little room beside the pinned footer. */
export const opensFull = () => viewportRem() < SHORT_REM;

/** `isCrampedScreen`, kept current: there a pinned footer would leave the form no height. */
export function useCrampedSheet(): boolean {
  const [cramped, setCramped] = useState(isCrampedScreen);
  const [probe, setProbe] = useState<HTMLElement | null>(null);
  const measure = () => setCramped(isCrampedScreen());
  useEffect(() => {
    const onResize = () => setCramped(isCrampedScreen());
    window.addEventListener("resize", onResize);
    // A probe one rem wide resizes when the text size changes, which fires no window event.
    const element = document.createElement("div");
    element.setAttribute("aria-hidden", "true");
    element.style.cssText =
      "position:fixed;inline-size:1rem;block-size:0;visibility:hidden;pointer-events:none";
    document.body.append(element);
    setProbe(element);
    return () => {
      window.removeEventListener("resize", onResize);
      element.remove();
    };
  }, []);
  useResizeObserver(probe, measure);
  return cramped;
}

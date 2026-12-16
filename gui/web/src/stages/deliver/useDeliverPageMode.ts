import { useCallback, useLayoutEffect, useState } from "react";
import { useResizeObserver } from "../../ui/useResizeObserver";
import type { DeliverStageProps } from "./deliverStageProps";

const NARROW_STAGE_REM = 50;
const SHORT_FRAME_ATTR = "data-frame-short";

function rootFontSizePx(): number {
  if (typeof window === "undefined") return 16;
  const parsed = Number.parseFloat(
    window.getComputedStyle(document.documentElement).fontSize,
  );
  return Number.isFinite(parsed) && parsed > 0 ? parsed : 16;
}

function isShortFrameActive(): boolean {
  if (typeof document === "undefined") return false;
  return document.documentElement.hasAttribute(SHORT_FRAME_ATTR);
}

/**
 * Resolves whether Deliver renders list-to-page instead of wide rail+bench.
 * Matches `layout === "phone"`, `data-frame-short`, or `@container dv-stage`
 * narrower than 50 rem (ignoring 0-width jsdom boxes so unit wide tests keep wide).
 */
export function useDeliverPageMode(
  stageEl: HTMLElement | null,
  layout: DeliverStageProps["layout"],
): { pageMode: boolean; shortFrame: boolean } {
  const compute = useCallback(() => {
    const shortFrame = isShortFrameActive();
    if (layout === "phone" || shortFrame) {
      return { pageMode: true, shortFrame };
    }
    const width = stageEl?.getBoundingClientRect().width ?? 0;
    const narrow = width > 0 && width < NARROW_STAGE_REM * rootFontSizePx();
    return { pageMode: narrow, shortFrame };
  }, [layout, stageEl]);

  const [mode, setMode] = useState(() => ({
    pageMode: layout === "phone" || isShortFrameActive(),
    shortFrame: isShortFrameActive(),
  }));

  const sync = useCallback(() => {
    const next = compute();
    setMode((prev) =>
      prev.pageMode === next.pageMode && prev.shortFrame === next.shortFrame
        ? prev
        : next,
    );
  }, [compute]);

  useResizeObserver(stageEl, sync, stageEl !== null);

  useLayoutEffect(() => {
    sync();

    const rootObserver =
      typeof MutationObserver !== "undefined"
        ? new MutationObserver(sync)
        : null;
    rootObserver?.observe(document.documentElement, {
      attributes: true,
      attributeFilter: [SHORT_FRAME_ATTR, "style", "class"],
    });
    window.addEventListener("resize", sync);
    return () => {
      rootObserver?.disconnect();
      window.removeEventListener("resize", sync);
    };
  }, [sync]);

  return mode;
}

import type { CSSProperties } from "react";
import type { SlotLook } from "../video/slotBuffers";

/** What draws a picture as *look* says, for a `video-monitor-media` element. */
export function slotLookProps({ fit, crop }: SlotLook) {
  return {
    "data-fit": fit,
    "data-framed": crop ? "true" : undefined,
    style: crop as CSSProperties | undefined,
  };
}

import { useCallback } from "react";
import { popoverSupported, showInTopLayer } from "./topLayerFloor";

/**
 * Props for a floating panel that must sit in the top layer while `active`:
 * spread `popover` on the element and pass `ref` as its ref. Flipping `active`
 * to `false` hides the popover and releases `topLayerFloor` without unmounting
 * the element. Without the Popover API both are inert and the panel keeps its
 * fixed `--z-menu` stacking.
 */
export function useTopLayerPanel(active = true) {
  const native = popoverSupported();
  const ref = useCallback(
    (panel: HTMLElement | null) => {
      if (!panel || !native || !active) return;
      return showInTopLayer(panel);
    },
    [native, active],
  );
  return { ref, popover: native ? ("manual" as const) : undefined };
}

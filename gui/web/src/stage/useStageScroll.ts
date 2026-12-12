import { useCallback, useLayoutEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import type { StageId } from "../types/stage";
import { useResizeObserver } from "../ui/useResizeObserver";

const MAX_RESTORE_FRAMES = 12;

/**
 * Keeps one scrolling pane's offset across a stage switch (the Script pane).
 * DOM only while the pane is up: the store hears the offset once, when the
 * pane unmounts, and `openStage` has already saved the stage's zoom by then.
 *
 * Returns a callback ref for a wrapper; `selector` names the scroller inside
 * it (the wrapper itself when omitted), because the scroller may mount after
 * the wrapper does. For responsive hosts that alternate between scrolling
 * and non-scrolling layouts, opt in with `activeScrollHost` so a layout clamp
 * does not replace the last offset of the inactive host.
 */
export function useStageScroll(
  stage: StageId,
  key: string,
  selector?: string,
  activeScrollHost = false,
): (node: HTMLElement | null) => void {
  // A project switch clears the stage view, but the old DOM node can still be
  // detached afterwards.  Include the epoch in the ref identity so that the
  // node is rebound to the new project's saved offset, and so cleanup can
  // distinguish a stale callback from an ordinary stage/key unmount.
  const projectEpoch = useDawStore((state) => state.projectEpoch);
  const cleanup = useRef<(() => void) | null>(null);
  const wrapper = useRef<HTMLElement | null>(null);
  const update = useRef<(() => void) | null>(null);
  useResizeObserver(
    () => {
      const node = wrapper.current;
      if (!node) return [];
      const child = selector ? node.querySelector(selector) : null;
      return child ? [node, child] : [node];
    },
    () => update.current?.(),
    activeScrollHost,
  );
  // Resolve a late-mounted or replaced child after every caller commit too.
  useLayoutEffect(() => update.current?.());

  return useCallback(
    (node: HTMLElement | null) => {
      cleanup.current?.();
      cleanup.current = null;
      wrapper.current = node;
      update.current = null;
      if (!node) return;
      const scroller = () =>
        selector ? node.querySelector<HTMLElement>(selector) : node;
      const saved =
        useDawStore.getState().stageViews[stage]?.panelScroll[key] ?? 0;
      let top = saved;
      let restoreTop = saved;
      let frame = 0;
      let tries = 0;
      const isActive = (el: HTMLElement) =>
        !activeScrollHost ||
        /^(auto|scroll)$/.test(getComputedStyle(el).overflowY);
      let active: HTMLElement | null = null;
      const restore = () => {
        const el = scroller();
        if (el && isActive(el)) {
          el.scrollTop = restoreTop;
          if (el.scrollTop === restoreTop) return;
        } else if (activeScrollHost) return;
        // The list can mount or measure after its wrapper: try again next frame.
        if (++tries < MAX_RESTORE_FRAMES)
          frame = requestAnimationFrame(restore);
      };
      const updateActive = () => {
        const el = scroller();
        const next = el && isActive(el) ? el : null;
        if (next !== active) {
          cancelAnimationFrame(frame);
          frame = 0;
          active = next;
          if (next) {
            restoreTop = top;
            tries = 0;
            restore();
          }
        }
      };
      if (activeScrollHost) updateActive();
      else restore();
      update.current = activeScrollHost ? updateActive : null;
      const onScroll = (e: Event) => {
        const el = scroller();
        if (
          e.target === el &&
          el &&
          isActive(el) &&
          (!activeScrollHost || active === el)
        )
          top = el.scrollTop;
      };
      node.addEventListener("scroll", onScroll, true);
      cleanup.current = () => {
        cancelAnimationFrame(frame);
        node.removeEventListener("scroll", onScroll, true);
        update.current = null;
        wrapper.current = null;
        if (
          top !== saved &&
          useDawStore.getState().projectEpoch === projectEpoch
        ) {
          useDawStore.getState().setPanelScroll(stage, key, top);
        }
      };
    },
    [stage, key, selector, projectEpoch, activeScrollHost],
  );
}

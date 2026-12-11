import { useCallback, useLayoutEffect, useState } from "react";
import { useIsFrameShort } from "../../system/useIsFrameShort";
import { useResizeObserver } from "../../ui/useResizeObserver";
import {
  bandHeight,
  dockBlock,
  type ScriptBarForm,
  scriptBarForm,
  stageMargin,
} from "./scriptBarForm";

const DOCK_OWN_REM = 4;

interface BarFormState {
  form: ScriptBarForm;
  band: number;
  foot: number;
  block: number;
}

const FLOATING: BarFormState = {
  form: "floating",
  band: 0,
  foot: 0,
  block: 0,
};

function drawn(rect: DOMRect | undefined) {
  return rect !== undefined && rect.height > 0 ? rect : undefined;
}

function bandOf(root: HTMLElement) {
  const doc = root.ownerDocument;
  const above = drawn(
    doc.querySelector("header.sys-app-header-host")?.getBoundingClientRect(),
  );
  const below = drawn(
    doc.querySelector('[aria-label="Player"]')?.getBoundingClientRect(),
  );
  const view = doc.defaultView;
  const viewport = view?.visualViewport?.height ?? view?.innerHeight ?? 0;
  const edge = below?.top ?? viewport;
  return {
    band: bandHeight({ above: above?.bottom ?? 0, below: edge }),
    foot: Math.max(0, viewport - edge),
  };
}

export function useScriptBarForm(
  root: HTMLElement | null,
  enabled: boolean,
  reserve: boolean,
): BarFormState {
  const [state, setState] = useState(FLOATING);
  const shortFrame = useIsFrameShort();
  const measure = useCallback(() => {
    if (!root || !enabled) {
      setState((was) => (was === FLOATING ? was : FLOATING));
      return;
    }
    const measured = bandOf(root);
    const band = Math.round(measured.band);
    const foot = Math.round(measured.foot);
    const rem = Number.parseFloat(
      root.ownerDocument.defaultView?.getComputedStyle(
        root.ownerDocument.documentElement,
      ).fontSize ?? "16",
    );
    setState((was) => {
      const form = scriptBarForm({ band, rem, was: was.form, shortFrame });
      const block = dockBlock(DOCK_OWN_REM * rem);
      return was.form === form &&
        was.band === band &&
        was.foot === foot &&
        was.block === block
        ? was
        : { form, band, foot, block };
    });
  }, [root, enabled, shortFrame]);
  useLayoutEffect(() => {
    measure();
    const view = root?.ownerDocument.defaultView;
    view?.addEventListener("resize", measure);
    return () => view?.removeEventListener("resize", measure);
  }, [measure, root]);
  useResizeObserver(() => root, measure, root !== null && enabled);
  const docked = state.form === "dock" && reserve;
  const { block } = state;
  const [drawn, setDrawn] = useState(0);
  const dockOf = useCallback(
    () => root?.querySelector<HTMLElement>(":scope > .sys-actions--dock"),
    [root],
  );
  const readDock = useCallback(() => {
    const dock = dockOf();
    setDrawn(
      dock
        ? Math.ceil(
            Math.max(dock.getBoundingClientRect().height, dock.scrollHeight),
          )
        : 0,
    );
  }, [dockOf]);
  useLayoutEffect(() => {
    if (docked) readDock();
    else setDrawn(0);
  }, [docked, block, readDock]);
  useResizeObserver(dockOf, readDock, docked);
  const held = stageMargin(state.band, Math.max(block, drawn));
  useLayoutEffect(() => {
    const frame = root?.closest<HTMLElement>(".stage-frame-body");
    if (!root || !frame || !docked) return;
    frame.style.scrollPaddingBlockEnd = `${held}px`;
    frame.style.marginBlockEnd = `${held}px`;
    return () => {
      frame.style.scrollPaddingBlockEnd = "";
      frame.style.marginBlockEnd = "";
    };
  }, [root, docked, held]);
  return state;
}

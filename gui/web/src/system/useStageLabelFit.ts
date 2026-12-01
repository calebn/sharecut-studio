import { type RefObject, useLayoutEffect, useRef } from "react";
import { useResizeObserver } from "../ui/useResizeObserver";
import { ROOT_ATTRIBUTES } from "./useBarFit";

export type StageLabelLevel = "all" | "record-icon" | "active";

interface Step {
  labels: StageLabelLevel;
  trim: string;
}

export const STAGE_LABEL_STEPS: readonly Step[] = [
  { labels: "all", trim: "" },
  { labels: "all", trim: "lean" },
  { labels: "all", trim: "lean tight" },
  { labels: "all", trim: "lean tight save" },
  { labels: "record-icon", trim: "lean tight save" },
  { labels: "active", trim: "lean save" },
  { labels: "all", trim: "lean tight save people" },
  { labels: "record-icon", trim: "lean tight save people" },
  { labels: "active", trim: "lean save people" },
  { labels: "all", trim: "lean tight save people more" },
  { labels: "record-icon", trim: "lean tight save people more" },
  { labels: "active", trim: "lean save people more" },
];

export const NAME_FLOOR_REM = 5.25;

const PARTS = ".sys-header-left > *, .sys-header-stages, .sys-header-right > *";

function drawn(el: Element): DOMRect | null {
  const rect = el.getBoundingClientRect();
  return rect.width > 1 && rect.height > 1 ? rect : null;
}

function rootRem(): number {
  return (
    Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
  );
}

function apply(host: HTMLElement, step: Step | null): void {
  if (!step) {
    delete host.dataset.stageLabels;
    delete host.dataset.headerTrim;
    return;
  }
  host.dataset.stageLabels = step.labels;
  if (step.trim) host.dataset.headerTrim = step.trim;
  else delete host.dataset.headerTrim;
}

function nameRoom(header: HTMLElement): { width: number; ok: boolean } {
  const title = header.querySelector<HTMLElement>(".sys-header-title");
  if (!title || getComputedStyle(title).position === "absolute") {
    return { width: 0, ok: true };
  }
  const floor = NAME_FLOOR_REM * rootRem();
  return {
    width: title.clientWidth,
    ok: title.clientWidth + 0.5 >= Math.min(title.scrollWidth, floor),
  };
}

function isWhole(header: HTMLElement): boolean {
  if (header.scrollWidth > header.clientWidth + 0.5) return false;
  const bounds = header.getBoundingClientRect();
  const boxes = Array.from(header.querySelectorAll(PARTS))
    .map(drawn)
    .filter((rect): rect is DOMRect => rect !== null);
  for (const [i, a] of boxes.entries()) {
    if (a.left < bounds.left - 0.5 || a.right > bounds.right + 0.5) {
      return false;
    }
    for (const b of boxes.slice(i + 1)) {
      const across = Math.min(a.right, b.right) - Math.max(a.left, b.left);
      const down = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
      if (across > 0.5 && down > 0.5) return false;
    }
  }
  return true;
}

function listWidth(host: HTMLElement): number {
  const list = host.querySelector(".sys-header-stages");
  return list ? list.getBoundingClientRect().width : 0;
}

function freesWidth(host: HTMLElement, step: Step): boolean {
  if (step.labels === "all") return true;
  apply(host, { labels: "all", trim: step.trim });
  const full = listWidth(host);
  apply(host, step);
  return Math.abs(listWidth(host) - full) > 0.5;
}

function chooseStep(host: HTMLElement, header: HTMLElement): number {
  const whole: Array<{ index: number; width: number }> = [];
  let last = 0;
  for (const [index, step] of STAGE_LABEL_STEPS.entries()) {
    apply(host, step);
    if (!freesWidth(host, step)) continue;
    last = index;
    if (!isWhole(header)) continue;
    const name = nameRoom(header);
    if (name.ok) return index;
    whole.push({ index, width: name.width });
  }
  if (whole.length === 0) return last;
  const widest = Math.max(...whole.map((entry) => entry.width));
  const near = whole.find((entry) => entry.width >= widest - rootRem());
  return near?.index ?? last;
}

function sizesOf(host: HTMLElement): string {
  const header = host.querySelector(".sys-app-header");
  const title = header?.querySelector<HTMLElement>(".sys-header-title");
  const parts = header ? Array.from(header.querySelectorAll(PARTS)) : [];
  return [
    document.documentElement.dataset.shell ?? "",
    host,
    ...parts,
    ...(title ? [title] : []),
  ]
    .map((el) => {
      if (typeof el === "string") return el;
      const rect = el.getBoundingClientRect();
      return `${Math.round(rect.width * 2)}x${Math.round(rect.height * 2)}`;
    })
    .concat(title ? [String(title.scrollWidth)] : [])
    .join(",");
}

function fitLabels(host: HTMLElement): void {
  const shell = document.documentElement.dataset.shell;
  const list = host.querySelector(".sys-header-stages");
  const header = host.querySelector<HTMLElement>(".sys-app-header");
  if (
    (shell !== "tablet" && shell !== "desktop") ||
    !list ||
    !header ||
    !drawn(list)
  ) {
    apply(host, null);
    return;
  }
  apply(host, STAGE_LABEL_STEPS[chooseStep(host, header)] ?? null);
}

function refit(host: HTMLElement, settled: { current: string }): void {
  fitLabels(host);
  settled.current = sizesOf(host);
}

function refitIfResized(host: HTMLElement, settled: { current: string }): void {
  if (sizesOf(host) !== settled.current) refit(host, settled);
}

export function useStageLabelFit(ref: RefObject<HTMLElement | null>): void {
  const settled = useRef("");
  useLayoutEffect(() => {
    const host = ref.current;
    if (host) refitIfResized(host, settled);
  });
  useResizeObserver(
    [
      ref,
      () =>
        ref.current ? Array.from(ref.current.querySelectorAll(PARTS)) : [],
    ],
    () => {
      const host = ref.current;
      if (host) refitIfResized(host, settled);
    },
  );
  useLayoutEffect(() => {
    const host = ref.current;
    if (!host) return;
    const again = () => refitIfResized(host, settled);
    const root = new MutationObserver(again);
    root.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ROOT_ATTRIBUTES,
    });
    const fonts = document.fonts;
    let live = true;
    void fonts?.ready.then(() => {
      if (live) again();
    });
    fonts?.addEventListener?.("loadingdone", again);
    const pointer = window.matchMedia?.("(pointer: coarse)");
    pointer?.addEventListener?.("change", again);
    return () => {
      live = false;
      root.disconnect();
      fonts?.removeEventListener?.("loadingdone", again);
      pointer?.removeEventListener?.("change", again);
    };
  }, [ref]);
}

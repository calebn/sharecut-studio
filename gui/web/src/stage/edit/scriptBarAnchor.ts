import type { Selection } from "../../types/project";
import type { AnchorRect } from "../../ui/anchoredPlacement";

export type WordsSelection = Extract<Selection, { kind: "transcriptRange" }>;

const esc = (value: string) => CSS.escape(value);

export function scriptWordAt(
  root: ParentNode,
  selection: WordsSelection,
  index: number,
): HTMLElement | null {
  const key = esc(`${selection.trackId}:${selection.sourceId ?? ""}:${index}`);
  return root.querySelector<HTMLElement>(
    `.sys-script-word[data-word-key="${key}"], .sys-script-word[data-word-key$=":${key}"]`,
  );
}

function boxOf(element: Element): AnchorRect {
  const { left, top, right, bottom } = element.getBoundingClientRect();
  return { left, top, right, bottom };
}

function union(boxes: readonly AnchorRect[]): AnchorRect {
  return {
    left: Math.min(...boxes.map((box) => box.left)),
    top: Math.min(...boxes.map((box) => box.top)),
    right: Math.max(...boxes.map((box) => box.right)),
    bottom: Math.max(...boxes.map((box) => box.bottom)),
  };
}

export function scriptSelectionBox(
  first: HTMLElement,
  selection: WordsSelection,
  region: AnchorRect,
): AnchorRect {
  const script = first.closest<HTMLElement>(".sys-script") ?? first;
  const last = Math.max(selection.startWordIndex, selection.endWordIndex);
  const end =
    selection.startWordIndex === selection.endWordIndex
      ? first
      : scriptWordAt(script, selection, last);
  const handles = [...script.querySelectorAll<HTMLElement>(".sys-handle")];
  const reach = Math.max(
    0,
    ...[...script.querySelectorAll<HTMLElement>(".sys-handle-knob")].map(
      (element) => element.getBoundingClientRect().height,
    ),
    ...handles.map(
      (handle) =>
        Number.parseFloat(getComputedStyle(handle, "::after").height) || 0,
    ),
  );
  const half = Math.max(
    0,
    ...handles.map((handle) => handle.getBoundingClientRect().width / 2),
  );
  const box = union([boxOf(first), ...(end ? [boxOf(end)] : [])]);
  return {
    left: box.left - half,
    right: box.right + half,
    top: box.top - reach,
    bottom: end
      ? boxOf(end).bottom + reach
      : Math.max(box.bottom, region.bottom),
  };
}

function rectOf(element: Element | null | undefined): AnchorRect | null {
  if (!element) return null;
  const rect = boxOf(element);
  return rect.right > rect.left && rect.bottom > rect.top ? rect : null;
}

export function scriptChromeBoxes(first: HTMLElement): {
  header: AnchorRect | null;
  find: AnchorRect | null;
  topChrome: AnchorRect | null;
} {
  const script = first.closest(".sys-script");
  const header = rectOf(script?.querySelector(".sys-script-header"));
  const find = rectOf(script?.querySelector(".sys-edit-find"));
  const boxes = [header, find].filter((box): box is AnchorRect => box !== null);
  return {
    header,
    find,
    topChrome: boxes.length > 0 ? union(boxes) : null,
  };
}

export function scriptRegion(first: HTMLElement, scroller: AnchorRect) {
  const { topChrome } = scriptChromeBoxes(first);
  const clearTop = topChrome ? topChrome.bottom : 0;
  return { ...scroller, top: Math.max(scroller.top, clearTop) };
}

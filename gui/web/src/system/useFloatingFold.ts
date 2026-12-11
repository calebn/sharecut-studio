import {
  type ReactNode,
  type RefObject,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { isUnavailable, useDisabledReasonNote } from "../ui/disabledReason";
import { useResizeObserver } from "../ui/useResizeObserver";
import {
  type BarItem,
  foldDock,
  isOptionsRow,
  slotsOf,
} from "./actionBarSlots";

type Folded = {
  readonly items: readonly BarItem[];
  readonly more: readonly BarItem[];
  readonly note: ReactNode;
};

type FoldInput = {
  readonly row: RefObject<HTMLElement | null>;
  readonly items: readonly BarItem[];
  readonly more: readonly BarItem[];
  readonly avail: number | null | undefined;
  readonly shape: string;
};

function splitFirst(items: readonly BarItem[]): readonly BarItem[] {
  const split = items.findIndex((item) => item.id === "split");
  const hear = items.findIndex((item) => item.id === "hear");
  if (hear < 0 || split < hear) return items;
  const ranked = [...items];
  ranked.splice(hear, 0, ...ranked.splice(split, 1));
  return ranked;
}

export function useFloatingFold({
  row,
  items,
  more,
  avail,
  shape,
}: FoldInput): Folded {
  const gated = items.find((item) => isUnavailable(item.disabledReason));
  const { note, describedBy: linked } = useDisabledReasonNote(
    gated?.disabledReason,
    "sys-actions-reason",
  );
  const describedBy = linked["aria-describedby"];
  const [css, setCss] = useState(0);
  const limit = avail === undefined ? css : avail;
  const sig = `${items.map((item) => `${item.id}:${item.label ?? ""}`).join()}|${shape}|${limit}`;
  const [fit, setFit] = useState<{ sig: string; cap: number } | null>(null);
  const focused = useRef<Element | null>(null);
  const slots = slotsOf(
    items.filter((item) => item.id !== "more" && item.id !== "inspect"),
  ).length;
  const cap = limit === null ? null : fit?.sig === sig ? fit.cap : null;
  const check = () => {
    const el = row.current;
    const bar = el?.parentElement;
    if (!el || !bar) return;
    const frame = bar.offsetWidth - el.clientWidth;
    if (cap === null) bar.dataset.naturalWidth = `${el.scrollWidth + frame}`;
    if (cap !== null && cap < 0) bar.dataset.compact = "";
    else delete bar.dataset.compact;
    if (avail === undefined) {
      const fromCss = Math.round(
        Number.parseFloat(getComputedStyle(bar).maxWidth) || 0,
      );
      if (fromCss !== css) setCss(fromCss);
    }
    if (limit === null || limit <= 0 || (cap !== null && cap < 0)) return;
    if (el.scrollWidth + frame > limit + 1) {
      if (el.contains(document.activeElement))
        focused.current = document.activeElement;
      setFit({ sig, cap: (cap ?? slots + 1) - 1 });
    }
  };
  useLayoutEffect(() => {
    const lost = focused.current;
    focused.current = null;
    if (lost && !lost.isConnected)
      row.current
        ?.querySelector<HTMLElement>('button[aria-haspopup="menu"]')
        ?.focus({ preventScroll: true });
  });
  useLayoutEffect(check);
  useResizeObserver(row, check);
  const tag = (item: BarItem) =>
    item === gated && describedBy ? { ...item, describedBy } : item;
  if (cap === null) return { items: items.map(tag), more, note };
  const folded = foldDock(splitFirst(items), more, 0, Math.max(0, cap));
  const kept = new Set(folded.items.map((item) => item.id));
  const rows = folded.more.filter(
    (item) => !(isOptionsRow(item) && kept.has(item.id)),
  );
  const inspect = items.find((item) => item.id === "inspect");
  const showInspect = inspect !== undefined && cap >= 0;
  const shown = items.filter(
    (item) => kept.has(item.id) || (showInspect && item === inspect),
  );
  const moreItem = items.find((item) => item.id === "more") ?? {
    id: "more" as const,
  };
  const hidden = gated !== undefined && !shown.includes(gated);
  const at = shown.findIndex((item) => item === inspect);
  const withMore = [
    ...shown.slice(0, at < 0 ? shown.length : at),
    ...(rows.length > 0 || (inspect && !showInspect)
      ? [hidden && describedBy ? { ...moreItem, describedBy } : moreItem]
      : []),
    ...(at < 0 ? [] : shown.slice(at)),
  ];
  return {
    items: withMore.map(tag),
    more: inspect && !showInspect ? [inspect, ...rows] : rows,
    note,
  };
}

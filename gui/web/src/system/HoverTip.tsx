import {
  type ReactNode,
  type RefObject,
  useEffect,
  useLayoutEffect,
  useRef,
} from "react";
import { createPortal } from "react-dom";
import { type AnchorRect, besideReach } from "../ui/anchoredPlacement";
import { useAnchoredPanel } from "../ui/useAnchoredPanel";
import { useStableCallback } from "../utils/useStableCallback";
import { pointerHeld } from "./useHoverTip";

export type TipReach = (x: number, y: number) => boolean;

let shownTip: { close: () => void } | null = null;

type HoverTipProps = {
  id: string;
  anchor: RefObject<HTMLElement | null>;
  children: ReactNode;
  onDismiss: () => void;
  onShown?: (reach: TipReach | null) => void;
  onGone?: () => void;
  beside?: boolean;
  rect?: () => AnchorRect | null;
  moves?: unknown;
};

export function HoverTip({
  id,
  anchor,
  children,
  onDismiss,
  onShown,
  onGone,
  beside = false,
  rect,
  moves,
}: HoverTipProps) {
  const panel = useRef<HTMLSpanElement>(null);
  const over = useRef(false);
  const gone = useRef(onGone);
  gone.current = onGone;
  const close = useStableCallback(onDismiss);
  useAnchoredPanel(
    panel,
    {
      reason: "A tip names the mark it hangs over",
      ref: anchor,
      prefer: beside ? "inline-end" : "above",
      rect,
      moves,
    },
    true,
  );
  useLayoutEffect(
    () => () => {
      if (over.current) gone.current?.();
    },
    [],
  );
  useEffect(() => {
    const self = { close };
    shownTip?.close();
    shownTip = self;
    return () => {
      if (shownTip === self) shownTip = null;
    };
  }, [close]);
  useEffect(() => {
    const reach: TipReach = (x, y) => {
      const tip = panel.current;
      const box = rect?.() ?? anchor.current?.getBoundingClientRect();
      const drawn = tip?.getBoundingClientRect();
      const inline = tip?.dataset.side?.startsWith("inline");
      if (!inline || !box || !drawn?.width) return false;
      const area = besideReach(box, drawn);
      return (
        x >= area.left && x <= area.right && y >= area.top && y <= area.bottom
      );
    };
    onShown?.(reach);
    return () => onShown?.(null);
  }, [onShown, rect, anchor]);
  useEffect(() => {
    const watch = new AbortController();
    const take = (event: KeyboardEvent) => {
      event.preventDefault();
      event.stopPropagation();
      close();
    };
    document.addEventListener(
      "keydown",
      (event) => {
        const focus = document.activeElement;
        const ours =
          focus === null || focus === document.body || focus === anchor.current;
        if (event.key === "Escape" && ours && !pointerHeld()) take(event);
      },
      { signal: watch.signal, capture: true },
    );
    document.addEventListener(
      "keydown",
      (event) => {
        if (event.key === "Escape" && !event.defaultPrevented) take(event);
      },
      { signal: watch.signal },
    );
    return () => watch.abort();
  }, [anchor, close]);
  return createPortal(
    <span
      ref={panel}
      id={id}
      role="tooltip"
      className="sys-tip"
      onPointerEnter={() => {
        over.current = true;
      }}
      onPointerLeave={() => {
        over.current = false;
      }}
    >
      {children}
    </span>,
    document.body,
  );
}

import { type ReactNode, type RefObject, useEffect, useRef } from "react";
import { createPortal } from "react-dom";
import { useAnchoredPanel } from "../ui/useAnchoredPanel";

type HoverTipProps = {
  id: string;
  anchor: RefObject<HTMLElement | null>;
  children: ReactNode;
  onDismiss: () => void;
  onShown?: (shown: boolean) => void;
  beside?: boolean;
};

export function HoverTip({
  id,
  anchor,
  children,
  onDismiss,
  onShown,
  beside = false,
}: HoverTipProps) {
  const panel = useRef<HTMLSpanElement>(null);
  useAnchoredPanel(
    panel,
    {
      reason: "A tip names the mark it hangs over",
      ref: anchor,
      prefer: beside ? "inline-end" : "above",
    },
    true,
  );
  useEffect(() => {
    onShown?.(true);
    return () => onShown?.(false);
  }, [onShown]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      onDismiss();
    };
    document.addEventListener("keydown", onKey, true);
    return () => document.removeEventListener("keydown", onKey, true);
  }, [onDismiss]);
  return createPortal(
    <span ref={panel} id={id} role="tooltip" className="sys-tip">
      {children}
    </span>,
    document.body,
  );
}

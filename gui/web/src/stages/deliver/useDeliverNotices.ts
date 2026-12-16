import { useCallback, useRef, useState } from "react";
import { useDawStore } from "../../state/dawStore";
import type { ToastState } from "../../ui";

export type DeliverNotices = ReturnType<typeof useDeliverNotices>;

export function useDeliverNotices() {
  const [toast, setToast] = useState<ToastState | null>(null);
  const [undo, setUndo] = useState<(() => void) | null>(null);
  const carried = useRef<string | null>(null);
  const announce = useCallback(
    (message: string) =>
      useDawStore.getState().announceStatus(message, { toast: false }),
    [],
  );
  const carry = (message: string) => {
    const refusal = carried.current;
    carried.current = null;
    if (!refusal) return message;
    return /[.!?]$/.test(refusal)
      ? `${refusal} ${message}`
      : `${refusal}. ${message}`;
  };
  const notify = (message: string, onUndo?: () => string | void) => {
    const text = carry(message);
    setToast({ id: Date.now(), message: text });
    announce(text);
    setUndo(
      onUndo
        ? () => () => {
            setToast(null);
            const shown = onUndo();
            if (shown) notify(shown);
          }
        : null,
    );
    return text;
  };
  const show = (message: string) => {
    if (toast === null || undo === null) return notify(message);
    const text = carry(message);
    announce(text);
    return text;
  };
  const refuse = (message: string) => {
    carried.current = show(message);
  };
  const report = (message: string) =>
    carried.current ? show(message) : announce(message);
  return {
    toast,
    undo,
    announce,
    notify,
    refuse,
    report,
    carrying: () => carried.current !== null,
    dropCarried: () => {
      carried.current = null;
    },
    dismiss: () => setToast(null),
  };
}

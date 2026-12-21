import {
  createContext,
  type KeyboardEvent,
  type ReactNode,
  type Ref,
} from "react";
import { useDawStore } from "../../state/dawStore";
import { overlayOpen } from "../../ui/modalGate";
import {
  cancelInlineConfirm,
  hasInlineConfirm,
} from "../../utils/inlineConfirmGate";

export type BenchHeading = {
  level: 2 | 3;
  ref?: Ref<HTMLHeadingElement>;
  title?: string;
};

export const DeliverBenchHeading = createContext<BenchHeading | null>(null);

export const DeliverBenchFooter = createContext<ReactNode>(null);

export const NESTED_HEADING: BenchHeading = { level: 3 };

/** True while an overlay, inline confirm, open sheet, or tunnel popover owns Back first. */
export function hasOpenOverlay(): boolean {
  if (
    hasInlineConfirm() ||
    overlayOpen() ||
    useDawStore.getState().openSheet !== null
  ) {
    return true;
  }
  return (
    document.querySelector(
      '.share-tunnel-fix-btn[aria-expanded="true"], [role="dialog"], [role="menu"]',
    ) !== null
  );
}

/** Dismiss the innermost open overlay, inline confirm, or sheet on Back (4.8a). */
export function dismissOpenOverlay(): void {
  if (cancelInlineConfirm()) return;
  const fixTrigger = document.querySelector<HTMLElement>(
    '.share-tunnel-fix-btn[aria-expanded="true"]',
  );
  const active =
    document.activeElement instanceof HTMLElement &&
    document.activeElement.isConnected
      ? document.activeElement
      : (fixTrigger ?? document);
  active.dispatchEvent(
    new KeyboardEvent("keydown", {
      key: "Escape",
      bubbles: true,
      cancelable: true,
    }),
  );
  if (
    fixTrigger &&
    fixTrigger.getAttribute("aria-expanded") === "true" &&
    !overlayOpen()
  ) {
    fixTrigger.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Escape",
        bubbles: true,
        cancelable: true,
      }),
    );
  }
  const { openSheet, setOpenSheet } = useDawStore.getState();
  if (openSheet !== null && !overlayOpen()) {
    setOpenSheet(null);
  }
}

const POPOVER = '[popover], [role="dialog"], [role="menu"], [role="listbox"]';
const FIELD =
  'textarea, select, [contenteditable="true"], [role="spinbutton"], [role="slider"], input:not([type="button"], [type="checkbox"], [type="radio"])';

const isRtl = (el: Element) =>
  el.closest("[dir]")?.getAttribute("dir") === "rtl";

/**
 * Handles Deliver bench `Escape` and back-arrow navigation shared by wide benches
 * and list-to-page sub-pages: `Esc` inside the bench focuses the bench heading,
 * and `Esc` or `←` (`→` in RTL) on the heading triggers `onBack`.
 */
export function handleBenchKeyDown(
  event: KeyboardEvent<HTMLElement>,
  {
    heading,
    onBack,
    blocked = false,
  }: {
    heading: HTMLHeadingElement | null;
    onBack: () => boolean | undefined;
    blocked?: boolean;
  },
): void {
  if (
    blocked ||
    event.defaultPrevented ||
    event.altKey ||
    event.ctrlKey ||
    event.metaKey ||
    !heading
  ) {
    return;
  }
  const target = event.target as HTMLElement;
  const back = isRtl(target) ? "ArrowRight" : "ArrowLeft";
  if (target === heading) {
    if (event.key !== "Escape" && event.key !== back) return;
    if (onBack() === false) return;
    event.preventDefault();
    return;
  }
  if (
    event.key !== "Escape" ||
    target.closest(POPOVER) ||
    target.matches(FIELD)
  ) {
    return;
  }
  event.preventDefault();
  heading.focus();
}

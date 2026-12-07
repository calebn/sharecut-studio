import { type RefObject, useLayoutEffect, useRef } from "react";
import { useResizeObserver } from "../ui/useResizeObserver";

/**
 * How many things the bar can give up, in order. system.css applies the
 * matching rules at each threshold.
 */
export const MAX_FIT_LEVEL = 10;

/**
 * The lowest level at which `fits` is true; the last level when none is.
 * `fits` is monotone (a higher level never draws more), so the search starts
 * from `start`, the level the bar last settled at, and walks to the boundary.
 */
export function findFitLevel(
  fits: (level: number) => boolean,
  start = 0,
  max: number = MAX_FIT_LEVEL,
): number {
  let level = Math.min(Math.max(start, 0), max);
  if (level === max || fits(level)) {
    while (level > 0 && fits(level - 1)) level -= 1;
    return level;
  }
  while (level + 1 < max) {
    level += 1;
    if (fits(level)) return level;
  }
  return max;
}

interface Box {
  left: number;
  right: number;
}

/** The status line's box when it is drawn (not visually hidden), else null. */
function statusPill(column: Element): Element | null {
  const holder = column.querySelector(".sys-player-status");
  if (!holder || getComputedStyle(holder).position === "absolute") return null;
  return holder;
}

/** The span the visible children of a column take, or null when it holds none. */
function extent(column: Element): Box | null {
  let left = Number.POSITIVE_INFINITY;
  let right = Number.NEGATIVE_INFINITY;
  for (const child of Array.from(column.children)) {
    // A status squeezed to nothing still has its pill; a hidden one is 1 px.
    const drawn = child.classList.contains("sys-player-status")
      ? statusPill(column)?.firstElementChild
      : child;
    const rect = drawn?.getBoundingClientRect();
    if (!rect || rect.width <= 2) continue;
    left = Math.min(left, rect.left);
    right = Math.max(right, rect.right);
  }
  return left <= right ? { left, right } : null;
}

/**
 * True when what the bar draws at its current level is whole: no column's
 * content runs into the column before it or past the bar's edges, and the
 * status text is not cut short. Geometry only, so it does not depend on the font.
 */
function barFits(host: HTMLElement): boolean {
  const bar = host.firstElementChild;
  if (!bar) return true;
  const outer = bar.getBoundingClientRect();
  const boxes = Array.from(bar.children).map(extent);
  let previous = outer.left;
  for (const box of boxes) {
    if (!box) continue;
    if (box.left < previous - 0.5) return false;
    previous = box.right;
  }
  if (previous > outer.right + 0.5) return false;
  const holder = statusPill(bar);
  const pill = holder?.firstElementChild;
  if (holder && pill) {
    const room = holder.getBoundingClientRect();
    const own = pill.getBoundingClientRect();
    if (own.right > room.right + 0.5 || own.left < room.left - 0.5)
      return false;
  }
  const text = holder?.querySelector(".sys-player-pill-text");
  // Visually hidden text (position: absolute, 1 px) is not cut short.
  return (
    !text ||
    getComputedStyle(text).position === "absolute" ||
    text.scrollWidth <= text.clientWidth
  );
}

/** The three columns and everything in them: what the bar's size and its contents' sizes tell. */
const CONTENTS =
  ".sys-player-left, .sys-player-center, .sys-player-right, .sys-player-left > *, .sys-player-center > *, .sys-player-right > *";

/** The sizes of the bar and of what is in its columns, as one string. */
function sizesOf(host: HTMLElement): string {
  return [host, ...Array.from(host.querySelectorAll(CONTENTS))]
    .map((el) => {
      const rect = el.getBoundingClientRect();
      return `${Math.round(rect.width * 2)}x${Math.round(rect.height * 2)}`;
    })
    .join(",");
}

const FIT_THRESHOLDS = Array.from({ length: MAX_FIT_LEVEL + 1 }, (_, level) =>
  Array.from({ length: level }, (_, index) => index + 1).join(" "),
);

function setFitLevel(host: HTMLElement, level: number): void {
  host.dataset.fit = String(level);
  host.dataset.fitAtLeast = FIT_THRESHOLDS[level]!;
}

/** Applies the lowest level at which the bar fits. */
function fitBar(host: HTMLElement): void {
  setFitLevel(
    host,
    findFitLevel(
      (level) => {
        setFitLevel(host, level);
        return barFits(host);
      },
      Number(host.dataset.fit ?? 0),
    ),
  );
}

/** Fits the bar and keeps the sizes it ended with, so a report of those sizes does nothing. */
function refit(host: HTMLElement, settled: { current: string }): void {
  fitBar(host);
  settled.current = sizesOf(host);
}

/** Fits the bar again only when the sizes are not the ones the last search ended with. */
function refitIfResized(host: HTMLElement, settled: { current: string }): void {
  if (sizesOf(host) !== settled.current) refit(host, settled);
}

/** The attributes of `<html>` that can change what the bar draws or how wide it draws it. */
export const ROOT_ATTRIBUTES = [
  "style",
  "class",
  "lang",
  "data-theme",
  "data-shell",
  "data-frame-short",
];

interface FitProps {
  time: string;
  cuts?: string;
  speed?: { rate: number; disabledReason?: string };
  solo?: { label: string };
  state?: string;
  errorLabel?: string;
  status?: string;
  guest?: boolean;
  following?: { name: string; detail?: string };
  hearMenu?: unknown;
  onComment?: unknown;
  onClearSolo?: unknown;
  history?: unknown;
  timeOpen?: boolean;
}

/**
 * What, besides a size, can change the fit: the strings and flags the bar
 * draws. Not `time` itself (it changes every tick and a digit's width is fixed),
 * only its length (the clock gaining a digit).
 */
export function barFitKey(props: FitProps): string {
  return [
    props.time.length,
    props.cuts,
    props.speed?.rate,
    props.speed?.disabledReason,
    props.solo?.label,
    props.onClearSolo ? "clearsolo" : "",
    props.state,
    props.errorLabel,
    props.status,
    props.guest ? "guest" : "host",
    props.following?.name,
    props.following?.detail,
    props.hearMenu ? "hear" : "",
    props.onComment ? "comment" : "",
    props.history ? "history" : "",
    props.timeOpen ? "typing" : "",
  ].join("|");
}

/**
 * Sets `data-fit` on the bar's host before the first paint and again when
 * something that can change the fit changes: `key` (see `barFitKey`), a size
 * of the bar or of what is in its columns (a ResizeObserver: a pill appearing,
 * a name changing, the clock gaining a digit), a few attributes of `<html>`
 * (the text size, the theme), the fonts finishing loading, or the pointer type.
 * A re-render that changes none of them measures nothing. A search changes the
 * columns' sizes and so wakes the observer again; the sizes at the end of a
 * search are kept, and a report of the same sizes (whatever woke it: the
 * observer, an attribute, the fonts, the pointer) does nothing, so one change
 * costs one search (at most two with the key). `on` false for the dock and the
 * expanded form: no attribute, no observers.
 */
export function useBarFit(
  ref: RefObject<HTMLElement | null>,
  on: boolean,
  key: string,
) {
  /** The sizes the last search ended with. */
  const settled = useRef("");
  /** The bar and the key the last search was for. */
  const fitted = useRef<{ host: HTMLElement; key: string } | null>(null);
  // No dependency list: the bar's host can change without any input here
  // changing; a render with the same host and key does nothing.
  useLayoutEffect(() => {
    const host = ref.current;
    if (!on || !host) {
      fitted.current = null;
      return;
    }
    if (fitted.current?.host === host && fitted.current.key === key) return;
    fitted.current = { host, key };
    refit(host, settled);
  });
  useResizeObserver(
    [
      ref,
      () =>
        ref.current ? Array.from(ref.current.querySelectorAll(CONTENTS)) : [],
    ],
    () => {
      const host = ref.current;
      if (host) refitIfResized(host, settled);
    },
    on,
  );
  useLayoutEffect(() => {
    const host = ref.current;
    if (!on || !host) return;
    const again = () => refitIfResized(host, settled);
    const recoverHiddenFocus = (event: FocusEvent) => {
      const control = event.target;
      if (
        event.relatedTarget === null &&
        control instanceof HTMLButtonElement &&
        control.matches(
          ".sys-player-skip, .sys-pill-x, .sys-player-hear-more, .sys-player-ab button, .sys-player-comment, .sys-player-retry",
        ) &&
        control.getClientRects().length === 0 &&
        host.ownerDocument.hasFocus()
      ) {
        const home = control.matches(
          ".sys-player-hear-more, .sys-player-ab button, .sys-player-comment, .sys-player-retry",
        )
          ? [".sys-player-expand", "[data-player-expand]"]
              .map((selector) =>
                host.querySelector<HTMLButtonElement>(selector),
              )
              .find(
                (button) =>
                  button && getComputedStyle(button).display !== "none",
              )
          : null;
        (home ?? host.querySelector<HTMLButtonElement>(".sys-play-btn"))?.focus(
          {
            preventScroll: true,
          },
        );
      }
    };
    host.addEventListener("focusout", recoverHiddenFocus);
    // A text-size or theme change sets an attribute on <html>: the widths of the
    // contents change, the bar's does not. Other attributes and style writes
    // that leave the sizes alone cost one read of them and no search.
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
      host.removeEventListener("focusout", recoverHiddenFocus);
      root.disconnect();
      fonts?.removeEventListener?.("loadingdone", again);
      pointer?.removeEventListener?.("change", again);
    };
  }, [ref, on]);
}

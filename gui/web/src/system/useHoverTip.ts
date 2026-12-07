import {
  type FocusEvent,
  type PointerEvent,
  type RefObject,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import type { TipReach } from "./HoverTip";

const WARM_MS = 300;
let lastDelayedClose = Number.NEGATIVE_INFINITY;
let held = false;
let tabbed = false;
let triggers = 0;
let presses: AbortController | null = null;

export const pointerHeld = () => held;

function watchPresses() {
  triggers += 1;
  if (!presses) {
    presses = new AbortController();
    for (const type of ["pointerdown", "pointerup", "pointercancel"]) {
      document.addEventListener(
        type,
        () => {
          held = type === "pointerdown";
          tabbed = false;
        },
        { capture: true, signal: presses.signal },
      );
    }
    document.addEventListener(
      "keydown",
      (event) => {
        tabbed = event.key === "Tab";
      },
      { capture: true, signal: presses.signal },
    );
  }
  return () => {
    triggers -= 1;
    if (triggers > 0) return;
    presses?.abort();
    presses = null;
    held = false;
    tabbed = false;
  };
}

type TipHandlers = {
  onPointerEnter: (event: PointerEvent<HTMLElement>) => void;
  onPointerLeave: (event?: PointerEvent<HTMLElement>) => void;
  onFocus: (event: FocusEvent<HTMLElement>) => void;
  onBlur: () => void;
};

type HoverTipState<T extends HTMLElement> = {
  open: boolean;
  id: string;
  /** The ref callback for the trigger the tip hangs over. */
  setAnchor: (element: T | null) => void;
  anchor: RefObject<T | null>;
  /** Spread on the element that wraps the trigger and the tip. The tip is a portal, which React still counts inside it, so moving onto the tip keeps it open. */
  handlers: TipHandlers;
  dismiss: (keepClosed?: boolean) => void;
  onShown: (reach: TipReach | null) => void;
  leaveTrigger: () => void;
  keyDown: () => void;
};

type HoverTipOptions = {
  delayMs?: number;
};

export function useHoverTip<T extends HTMLElement>(
  options: HoverTipOptions = {},
): HoverTipState<T> {
  const { delayMs = 0 } = options;
  const id = useId();
  const anchor = useRef<T | null>(null);
  const setAnchor = useCallback((element: T | null) => {
    anchor.current = element;
  }, []);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const open = (hovered || focused) && !dismissed;
  const timer = useRef<number | undefined>(undefined);
  const hoverNow = useRef(false);
  const focusNow = useRef(false);
  const hoverOpened = useRef(false);
  const reach = useRef<TipReach | null>(null);
  const crossing = useRef<AbortController | null>(null);
  const dismissedNow = useRef(false);
  const skipFocus = useRef(false);
  const armed = useRef(false);
  const cancel = () => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
  };
  const hoverOpen = () => {
    hoverOpened.current = delayMs > 0;
    setHovered(true);
  };
  const end = () => {
    if (hoverNow.current || focusNow.current) return;
    if (hoverOpened.current && reach.current && !dismissedNow.current) {
      lastDelayedClose = performance.now();
    }
    hoverOpened.current = false;
    dismissedNow.current = false;
    setDismissed(false);
  };
  const onShown = useCallback((next: TipReach | null) => {
    reach.current = next;
  }, []);
  const dismiss = useCallback((keepClosed?: boolean) => {
    armed.current = keepClosed === true;
    window.clearTimeout(timer.current);
    timer.current = undefined;
    dismissedNow.current = true;
    setDismissed(true);
  }, []);
  const leave = () => {
    crossing.current?.abort();
    crossing.current = null;
    cancel();
    hoverNow.current = false;
    armed.current = false;
    setHovered(false);
    end();
  };
  const cross = (root: Element) => {
    const watch = new AbortController();
    crossing.current = watch;
    const away = (event: globalThis.PointerEvent | WheelEvent) => {
      const target = event.target as Node;
      if (root.contains(target)) {
        watch.abort();
        crossing.current = null;
      } else if (
        event.type !== "pointermove" ||
        !reach.current?.(event.clientX, event.clientY)
      ) {
        leave();
      }
    };
    for (const type of ["pointermove", "pointerdown", "wheel"] as const) {
      document.addEventListener(type, away, {
        capture: true,
        passive: true,
        signal: watch.signal,
      });
    }
  };
  useEffect(() => {
    const unwatch = watchPresses();
    return () => {
      unwatch();
      window.clearTimeout(timer.current);
      crossing.current?.abort();
    };
  }, []);
  return {
    open,
    id,
    setAnchor,
    anchor,
    onShown,
    dismiss,
    keyDown: () => {
      armed.current = false;
    },
    leaveTrigger: () => {
      if (!reach.current) leave();
    },
    handlers: {
      onPointerEnter: (event) => {
        if (event.pointerType === "touch") return;
        crossing.current?.abort();
        crossing.current = null;
        if (hoverNow.current) return;
        hoverNow.current = true;
        const sinceClose = performance.now() - lastDelayedClose;
        if (delayMs <= 0 || sinceClose < WARM_MS) {
          hoverOpen();
          return;
        }
        cancel();
        timer.current = window.setTimeout(hoverOpen, delayMs);
      },
      onPointerLeave: (event) => {
        if (event && reach.current?.(event.clientX, event.clientY)) {
          cross(event.currentTarget);
          return;
        }
        leave();
      },
      onFocus: (event) => {
        if (!event.target.matches(":focus-visible")) return;
        focusNow.current = true;
        if (skipFocus.current) {
          skipFocus.current = false;
          if (hoverNow.current || !tabbed) return;
        }
        hoverOpened.current = false;
        if (!held) {
          dismissedNow.current = false;
          setDismissed(false);
        }
        setFocused(true);
      },
      onBlur: () => {
        focusNow.current = false;
        skipFocus.current = armed.current;
        armed.current = false;
        setFocused(false);
        end();
      },
    },
  };
}

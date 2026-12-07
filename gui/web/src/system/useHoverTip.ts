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

const WARM_MS = 300;
let lastDelayedClose = Number.NEGATIVE_INFINITY;

type TipHandlers = {
  onPointerEnter: (event: PointerEvent<HTMLElement>) => void;
  onPointerLeave: () => void;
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
  dismiss: () => void;
  onShown: (shown: boolean) => void;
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
  const drawn = useRef(false);
  const dismissedNow = useRef(false);
  const cancel = () => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
  };
  const closing = () => {
    if (hoverOpened.current && drawn.current && !dismissedNow.current) {
      lastDelayedClose = performance.now();
    }
  };
  const hoverOpen = () => {
    hoverNow.current = true;
    hoverOpened.current = delayMs > 0;
    setHovered(true);
  };
  const onShown = useCallback((shown: boolean) => {
    drawn.current = shown;
  }, []);
  const dismiss = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
    dismissedNow.current = true;
    setDismissed(true);
  }, []);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return {
    open,
    id,
    setAnchor,
    anchor,
    onShown,
    dismiss,
    handlers: {
      onPointerEnter: (event) => {
        if (event.pointerType === "touch") return;
        const sinceClose = performance.now() - lastDelayedClose;
        if (delayMs <= 0 || sinceClose < WARM_MS) {
          hoverOpen();
          return;
        }
        cancel();
        timer.current = window.setTimeout(hoverOpen, delayMs);
      },
      onPointerLeave: () => {
        cancel();
        hoverNow.current = false;
        if (!focusNow.current) closing();
        hoverOpened.current = false;
        dismissedNow.current = false;
        setHovered(false);
        setDismissed(false);
      },
      onFocus: (event) => {
        if (!event.target.matches(":focus-visible")) return;
        focusNow.current = true;
        hoverOpened.current = false;
        setFocused(true);
      },
      onBlur: () => {
        cancel();
        focusNow.current = false;
        if (!hoverNow.current) closing();
        dismissedNow.current = false;
        setFocused(false);
        setDismissed(false);
      },
    },
  };
}

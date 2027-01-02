import {
  useCallback,
  useEffect,
  useEffectEvent,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useDawStore } from "../state/dawStore";
import {
  COACH_TIPS,
  type CoachTipId,
  coachTipOwner,
  dismissCoachTip,
  KEY_TIP,
  releaseCoachTip,
  showCoachTip,
  subscribeCoachTip,
  undoTipMoment,
} from "../utils/coachTip";

const NOT_ACTING_KEYS = new Set(["Shift", "Control", "Alt", "Meta", "Tab"]);

/** A key that does something: a modifier alone and Tab (which only moves focus) do not count. */
export function isActingKey(event: KeyboardEvent): boolean {
  return !NOT_ACTING_KEYS.has(event.key);
}

/**
 * Calls `onKey` for the next acting key while `enabled`, wherever focus is. It
 * listens in the capture phase and never stops or changes the key, so the key
 * still does its own job.
 */
export function useActingKeyDown(
  enabled: boolean,
  onKey: (event: KeyboardEvent) => void,
): void {
  const handle = useEffectEvent(onKey);
  useEffect(() => {
    if (!enabled) return;
    const listener = (event: KeyboardEvent) => {
      if (isActingKey(event)) handle(event);
    };
    window.addEventListener("keydown", listener, { capture: true });
    return () =>
      window.removeEventListener("keydown", listener, { capture: true });
  }, [enabled]);
}

export type CoachTipControl = {
  text: string;
  shown: boolean;
  /** Raise the tip. Ignored with the other kind of pointer, once seen, or while another is up. */
  show: () => void;
  dismiss: () => void;
  /** Free the slot without marking the tip seen, for a tip whose target went away. */
  release: () => void;
};

export function showCoachTipForTarget(id: CoachTipId, owner: symbol): void {
  const touch = useDawStore.getState().pointerKind === "coarse";
  if (touch === (id === KEY_TIP)) return;
  showCoachTip(id, owner);
}

export function useCoachTipDismiss(
  id: CoachTipId,
  owner: symbol,
  shown: boolean,
): void {
  useEffect(() => {
    if (!shown) return;
    // Capture: a listener added while the raising press is still dispatching
    // would otherwise catch that same press in the bubble phase.
    const onAction = (event: Event) => {
      if (coachTipOwner() !== owner) return;
      if ((event.target as Element | null)?.closest?.(".sys-coach-tip")) return;
      if (event instanceof KeyboardEvent && !isActingKey(event)) return;
      dismissCoachTip(id);
    };
    window.addEventListener("pointerdown", onAction, { capture: true });
    window.addEventListener("keydown", onAction, { capture: true });
    return () => {
      window.removeEventListener("pointerdown", onAction, { capture: true });
      window.removeEventListener("keydown", onAction, { capture: true });
    };
  }, [shown, id, owner]);
}

/**
 * One coach tip. `shown` is true only for the instance that raised it. While
 * it is up, the next pointer press or key outside the bubble dismisses it.
 */
export function useCoachTip(
  id: CoachTipId,
  providedOwner?: symbol,
): CoachTipControl {
  const [fallbackOwner] = useState(() => Symbol(id));
  const owner = providedOwner ?? fallbackOwner;
  const shown = useSyncExternalStore(
    subscribeCoachTip,
    () => coachTipOwner() === owner,
    () => false,
  );
  const mounted = useRef(true);
  const show = useCallback(() => {
    if (!mounted.current) return;
    showCoachTipForTarget(id, owner);
  }, [id, owner]);
  const dismiss = useCallback(() => dismissCoachTip(id), [id]);
  const release = useCallback(() => releaseCoachTip(owner), [owner]);

  useCoachTipDismiss(id, owner, shown);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      releaseCoachTip(owner);
    };
  }, [owner]);

  return { text: COACH_TIPS[id], shown, show, dismiss, release };
}

/** The Undo tip: raised by the first undoable edit while `enabled`. */
export function useUndoCoachTip(
  enabled: boolean,
  deferred = false,
): CoachTipControl {
  const tip = useCoachTip("undo");
  const moment = useDawStore((s) => undoTipMoment(s.feedbackToast));
  const { release, show } = tip;
  useEffect(() => {
    if (deferred) release();
    else if (enabled && moment !== null) show();
  }, [deferred, enabled, moment, release, show]);
  return { ...tip, shown: tip.shown && !deferred };
}

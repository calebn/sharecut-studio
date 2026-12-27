import {
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { useInterruptCancel } from "../hooks/useInterruptCancel";
import { InlineConfirm } from "../ui";
import {
  BUSY_REASON,
  gateProps,
  unavailableReason,
} from "../ui/disabledReason";
import { usePressHint } from "./usePressHint";

/** How long the stop is held. The ring fills in this time. */
export const HOLD_TO_STOP_MS = 600;
export const STOP_TITLE = "Stop this take?";
export const STOP_DETAIL = "Recording ends for everyone in the room.";
const STOP_PROMPT = `${STOP_TITLE} ${STOP_DETAIL}`;

export type RecordFace = "idle" | "live" | "paused" | "countdown";

const NAMES: Record<RecordFace, string> = {
  idle: "Record",
  live: "Stop take",
  paused: "Resume recording",
  countdown: "Start now",
};

const COUNTDOWN_DETAIL = "Skips the countdown";
const COUNTDOWN_CAPTION = "Tap to start now";

export type RecordButtonProps = {
  /** Idle starts a take, paused resumes it, live stops it on a hold, countdown starts it now. */
  face: RecordFace;
  /** The countdown face's 3, 2 or 1; null in the hold after 1. */
  numeral?: 1 | 2 | 3 | null;
  /** A record command is in flight. */
  busy?: boolean;
  /** Why it cannot be pressed ("Your mic is off. Start is available when a guest has accepted."). */
  disabledReason?: string;
  /** Idle: start. Paused: resume. */
  onStart: () => void;
  onStop: () => void;
  /** The Stop take question is about to open: clear whatever would cover it. */
  onAskStop?: () => void;
  /** Something has opened over the room: opening it answers Keep recording. */
  covered?: boolean;
  /** For a dock with no tooltips to hover. */
  words?: boolean;
  /** Id of the visible note for `disabledReason`. */
  describedBy?: string;
  startPrompt?: StartPromptView;
};

export type StartPromptView = {
  open: boolean;
  text: string;
  actionLabel: string;
  onWait: () => void;
  onStartWithout: () => void;
};

const RING_RADIUS = 30;

/**
 * The one control that records. A record-red circle starts or resumes; while live
 * it is a square in a ring, and holding it stops the take as the ring fills.
 * Keyboard and assistive tech cannot hold, so Enter or Space asks first. A small
 * caption under the live button says to hold; a tap on the button emphasises the caption.
 * A hold also ends, without stopping the take, when the page is interrupted: window
 * blur, pagehide, a hidden tab, a width change or a rotation.
 */
export function RecordButton({
  face,
  numeral = null,
  busy = false,
  disabledReason,
  onStart,
  onStop,
  onAskStop,
  covered = false,
  words = false,
  describedBy,
  startPrompt,
}: RecordButtonProps) {
  const [holding, setHolding] = useState(false);
  const hint = usePressHint();
  const [confirming, setConfirming] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const pressedFace = useRef<RecordFace | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const [seenFace, setSeenFace] = useState(face);
  if (seenFace !== face) {
    setSeenFace(face);
    setHolding(false);
    setConfirming(false);
  }
  const [seenCovered, setSeenCovered] = useState(covered);
  if (seenCovered !== covered) {
    setSeenCovered(covered);
    if (covered) setConfirming(false);
  }
  const descId = useId();
  const reason =
    unavailableReason(disabledReason) ?? (busy ? BUSY_REASON : undefined);
  const caption = face === "live" && reason === undefined;
  const countdown = face === "countdown";
  const promptOpen = startPrompt?.open === true && face === "idle";
  const pendingNote =
    startPrompt !== undefined && face === "idle" && reason === undefined;
  const pendingId = useId();
  const described =
    [
      caption || countdown ? descId : undefined,
      pendingNote ? pendingId : undefined,
      describedBy,
    ]
      .filter(Boolean)
      .join(" ") || undefined;
  const nudge = hint.shown && caption;
  const hideHint = hint.hide;

  // usePressHint's timer outlives a face change; clear it so a re-entered live face does not start emphasised.
  useEffect(() => {
    hideHint();
  }, [face, reason, hideHint]);

  useEffect(
    () => () => {
      window.clearTimeout(timer.current);
    },
    [],
  );

  const onPromptKey = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      startPrompt?.onWait();
    }
  };
  const hadPrompt = useRef(false);
  const promptHadFocus = useRef(false);
  const confirmed = useRef<"focused" | "busy" | null>(null);
  useEffect(() => {
    const closed = hadPrompt.current && !promptOpen;
    hadPrompt.current = promptOpen;
    if (!closed) {
      return;
    }
    const hadFocus = promptHadFocus.current;
    promptHadFocus.current = false;
    const active = document.activeElement;
    if (hadFocus && (active === null || active === document.body)) {
      buttonRef.current?.focus();
    }
  }, [promptOpen]);
  useEffect(() => {
    if (confirmed.current === null) {
      return;
    }
    if (busy) {
      confirmed.current = "busy";
      return;
    }
    if (confirmed.current === "busy") {
      confirmed.current = null;
      const active = document.activeElement;
      if (active === null || active === document.body) {
        buttonRef.current?.focus();
      }
    }
  }, [busy]);
  const claimFocus = () => {
    const active = document.activeElement;
    if (active === null || active === document.body) {
      promptHadFocus.current = true;
    }
  };
  const keepWaiting = () => {
    claimFocus();
    startPrompt?.onWait();
  };
  const startWithout = () => {
    claimFocus();
    confirmed.current = promptHadFocus.current ? "focused" : null;
    startPrompt?.onStartWithout();
  };

  useEffect(() => {
    if (!confirming && returnFocus.current) {
      returnFocus.current = false;
      buttonRef.current?.focus();
    }
  }, [confirming]);

  const reasonRef = useRef(reason);
  useEffect(() => {
    reasonRef.current = reason;
  }, [reason]);

  useEffect(() => {
    if (face !== "live") {
      window.clearTimeout(timer.current);
    }
  }, [face]);

  function closeConfirm() {
    returnFocus.current = true;
    setConfirming(false);
  }

  function press(event: PointerEvent<HTMLButtonElement>) {
    pressedFace.current = face;
    if (
      face !== "live" ||
      reason !== undefined ||
      event.button !== 0 ||
      holding
    ) {
      return;
    }
    event.currentTarget.setPointerCapture?.(event.pointerId);
    hint.hide();
    setHolding(true);
    timer.current = window.setTimeout(() => {
      setHolding(false);
      if (reasonRef.current === undefined) {
        onStop();
      }
    }, HOLD_TO_STOP_MS);
  }

  function click(event: MouseEvent<HTMLButtonElement>) {
    if (event.detail === 0 || pressedFace.current === face) {
      onStart();
    }
  }

  function release() {
    if (!holding) {
      return;
    }
    cancelHold();
    if (reasonRef.current !== undefined) {
      return;
    }
    hint.show();
  }

  function cancelHold() {
    window.clearTimeout(timer.current);
    timer.current = undefined;
    setHolding(false);
  }

  useInterruptCancel(cancelHold, holding);

  function key(event: KeyboardEvent<HTMLButtonElement>) {
    if (promptOpen) {
      onPromptKey(event);
    }
    if (face === "live" && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      // A repeat is the press that started the take, still held.
      if (reason === undefined && !event.repeat) {
        onAskStop?.();
        setConfirming(true);
      }
    }
  }

  return (
    <span className="sys-record">
      <button
        ref={buttonRef}
        type="button"
        className="sys-record-btn"
        data-face={face}
        data-holding={holding || undefined}
        aria-label={
          countdown && numeral !== null
            ? `${NAMES.countdown}, ${numeral}`
            : NAMES[face]
        }
        data-numeral={countdown ? (numeral ?? "hold") : undefined}
        {...gateProps(reason, {
          "aria-describedby": described,
          onClick: face === "live" ? undefined : click,
          onPointerDown: press,
          onPointerUp: release,
          onPointerCancel: release,
          onKeyDown: key,
          onContextMenu: (event: MouseEvent) => event.preventDefault(),
        })}
      >
        {countdown ? (
          <span className="sys-record-countdown" aria-hidden="true">
            <svg viewBox="0 0 64 64" className="sys-record-live">
              <circle
                className="sys-record-track"
                cx="32"
                cy="32"
                r={RING_RADIUS}
              />
              <circle
                className="sys-record-drain"
                cx="32"
                cy="32"
                r={RING_RADIUS}
                pathLength={1}
              />
            </svg>
            <span className="sys-record-numeral">{numeral ?? ""}</span>
          </span>
        ) : face === "live" ? (
          <svg
            viewBox="0 0 64 64"
            className="sys-record-live"
            aria-hidden="true"
          >
            <circle
              className="sys-record-track"
              cx="32"
              cy="32"
              r={RING_RADIUS}
            />
            <circle
              className="sys-record-fill"
              cx="32"
              cy="32"
              r={RING_RADIUS}
              pathLength={1}
            />
            <rect
              className="sys-record-square"
              x="22"
              y="22"
              width="20"
              height="20"
              rx="4"
            />
          </svg>
        ) : (
          <span className="sys-record-dot" aria-hidden="true" />
        )}
      </button>
      {face === "live" ? (
        <>
          <span
            className="sys-record-hint"
            aria-hidden="true"
            data-nudge={nudge || undefined}
          >
            {caption ? "Hold to stop" : "\u00A0"}
          </span>
          <span className="sr-only" role="status">
            {nudge ? "Hold to stop" : ""}
          </span>
        </>
      ) : countdown ? (
        <span className="sys-record-hint" data-countdown="" aria-hidden="true">
          {COUNTDOWN_CAPTION}
        </span>
      ) : words ? (
        <span className="sys-record-hint" aria-hidden="true">
          {face === "paused" ? "Resume" : "Record"}
        </span>
      ) : null}
      {pendingNote ? (
        <span id={pendingId} className="sr-only">
          {startPrompt?.text}
        </span>
      ) : null}
      {caption ? (
        <span id={descId} className="sr-only">
          Press Enter or Space to ask to stop, then confirm. Holding the button
          stops with a pointer.
        </span>
      ) : null}
      {countdown ? (
        <span id={descId} className="sr-only">
          {COUNTDOWN_DETAIL}
        </span>
      ) : null}
      {promptOpen && startPrompt ? (
        <div
          role="presentation"
          className="sys-record-confirm"
          onKeyDown={onPromptKey}
          onFocus={() => {
            promptHadFocus.current = true;
          }}
          onBlur={(event) => {
            promptHadFocus.current = event.currentTarget.contains(
              event.relatedTarget,
            );
          }}
        >
          <InlineConfirm
            prompt={startPrompt.text}
            keepLabel="Wait"
            actionLabel={startPrompt.actionLabel}
            tone="primary"
            onKeep={keepWaiting}
            onConfirm={startWithout}
          />
        </div>
      ) : null}
      {confirming ? (
        <div className="sys-record-confirm">
          <InlineConfirm
            prompt={STOP_PROMPT}
            keepLabel="Keep recording"
            actionLabel="Stop take"
            disabledReason={reason}
            onKeep={closeConfirm}
            onConfirm={() => {
              closeConfirm();
              if (reasonRef.current === undefined) {
                onStop();
              }
            }}
          />
        </div>
      ) : null}
    </span>
  );
}

import {
  type KeyboardEvent,
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { isImeKey } from "../utils/imeKey";
import {
  clampToSession,
  formatTime,
  formatTimeMs,
  parseGoToTime,
  parseTimecode,
} from "../utils/time";

const BAD_TIME = "Type a time like 12:04, 12m4s or 754.";
const NBSP = "\u00a0";

function repeatable(next: string, previous: string): string {
  return previous === next ? `${next}${NBSP}` : next;
}

function seedOf(time: string): string {
  const sec = parseTimecode(time) ?? 0;
  return formatTime(sec, { forceHours: time.split(":").length > 2 });
}

export function TimeGoTo({
  time,
  total,
  duration,
  onSeekTo,
  unavailable,
  describedBy,
  buttonRef,
  onOpenChange,
}: {
  time: string;
  total?: string;
  duration?: number;
  onSeekTo: (sec: number) => void;
  unavailable?: boolean;
  describedBy?: string;
  buttonRef?: RefObject<HTMLButtonElement | null>;
  onOpenChange?: (open: boolean) => void;
}) {
  const ownRef = useRef<HTMLButtonElement>(null);
  const toggleRef = buttonRef ?? ownRef;
  const inputRef = useRef<HTMLInputElement>(null);
  const restoreFocus = useRef(false);
  const seed = useRef("");
  const errorId = useId();
  const hintId = useId();
  const [open, setOpen] = useState(false);
  const report = useRef(onOpenChange);
  report.current = onOpenChange;
  const reported = useRef(false);
  const announce = (next: boolean) => {
    reported.current = next;
    report.current?.(next);
  };

  useEffect(
    () => () => {
      if (reported.current) report.current?.(false);
    },
    [],
  );
  const [text, setText] = useState("");
  const [invalid, setInvalid] = useState(false);
  const [announcement, setAnnouncement] = useState("");
  const [attempt, setAttempt] = useState(0);
  const hasTotal = total !== undefined && (duration ?? 0) > 0;
  const clock = hasTotal ? `${time} / ${total}` : time;
  const inert = unavailable || (duration !== undefined && duration <= 0);

  useLayoutEffect(() => {
    if (open) {
      inputRef.current?.focus();
      inputRef.current?.select();
    } else if (restoreFocus.current) {
      restoreFocus.current = false;
      toggleRef.current?.focus();
    }
  }, [open, toggleRef]);

  const close = (refocus: boolean) => {
    restoreFocus.current = refocus;
    setInvalid(false);
    setOpen(false);
    announce(false);
  };

  const commit = () => {
    if (text === seed.current) {
      close(true);
      return;
    }
    const sec = parseGoToTime(text);
    if (sec === null) {
      setInvalid(true);
      setAttempt((count) => count + 1);
      return;
    }
    const known = duration !== undefined && duration > 0;
    const landed = known ? clampToSession(sec, duration) : Math.max(0, sec);
    const atEnd = known && sec > duration;
    onSeekTo(sec);
    const timestamp = formatTimeMs(landed).replace(/\.?0+$/, "");
    const message = atEnd
      ? `Moved to ${timestamp}, the end.`
      : `Moved to ${timestamp}.`;
    setAnnouncement((previous) => repeatable(message, previous));
    close(true);
  };

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (isImeKey(event)) return;
    if (event.key === "Enter") {
      if (event.repeat) {
        event.preventDefault();
        return;
      }
      event.preventDefault();
      commit();
    } else if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    }
  };

  return (
    <span className="sys-player-time-field">
      {open ? (
        <input
          ref={inputRef}
          type="text"
          className="sys-player-time sys-player-time-input"
          aria-label="Go to time"
          aria-invalid={invalid ? "true" : undefined}
          aria-describedby={invalid ? errorId : hintId}
          placeholder="12:04"
          inputMode="text"
          enterKeyHint="go"
          autoComplete="off"
          autoCapitalize="off"
          spellCheck={false}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            setInvalid(false);
          }}
          onKeyDown={onKeyDown}
          onBlur={() => {
            if (!restoreFocus.current) close(false);
          }}
        />
      ) : (
        <button
          ref={toggleRef}
          type="button"
          className="sys-player-time"
          aria-label={`${clock}. Go to time`}
          aria-disabled={inert ? "true" : undefined}
          aria-describedby={inert ? describedBy : undefined}
          onClick={() => {
            if (inert) return;
            seed.current = seedOf(time);
            setText(seed.current);
            setOpen(true);
            announce(true);
          }}
        >
          <span className="sys-player-now">{time}</span>
          {hasTotal ? (
            <span className="sys-player-total">{` / ${total}`}</span>
          ) : null}
        </button>
      )}
      {open && !invalid ? (
        <span id={hintId} className="sr-only">
          {BAD_TIME}
        </span>
      ) : null}
      {invalid ? (
        <span
          key={attempt}
          id={errorId}
          role="alert"
          className="sys-player-time-error"
        >
          {BAD_TIME}
        </span>
      ) : null}
      <span className="sr-only" aria-live="polite">
        {announcement}
      </span>
    </span>
  );
}

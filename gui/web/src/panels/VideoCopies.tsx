import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { type VideoCopy, type VideoCopyList, videoCopyName } from "../record";
import { Button } from "../ui";
import { shareOrSave } from "../utils/shareOrSave";
import { formatByteCount } from "./videoSendCopy";

export type VideoCopiesProps = {
  readonly load: (signal: AbortSignal) => Promise<VideoCopyList>;
  readonly version: string;
  readonly place: "room" | "cover";
  readonly startOpen?: boolean;
};

type Outcome =
  | "idle"
  | "preparing"
  | "downloaded"
  | "shared"
  | "busy"
  | "sent"
  | "gone"
  | "failed";

type Pressed = {
  readonly copy: VideoCopy;
  readonly outcome: Outcome;
  readonly handed: boolean;
};

const REREAD_MS = 2000;
const SPENT: ReadonlySet<Outcome> = new Set(["sent", "gone"]);

const MESSAGES: Record<Outcome, string> = {
  idle: "",
  preparing: "",
  downloaded:
    "Check your downloads. Keep this page open until the video has finished downloading.",
  shared:
    "Check that the video is in Photos or Files before you close this page.",
  busy: "This part is in use. Try again in a moment.",
  sent: "This part has been sent.",
  gone: "This part is no longer on this device.",
  failed: "We couldn't read this part. Try again.",
};

const clock = (seconds: number): string => {
  const whole = Math.floor(seconds);
  return `${String(Math.floor(whole / 60))}:${String(whole % 60).padStart(2, "0")}`;
};

function partLine({
  recording,
  take,
  segment,
  bytes,
  span,
  writing,
  unplaced,
}: VideoCopy) {
  return [
    recording ? `Recording ${String(recording)}` : null,
    `Take ${String(take + 1)}, part ${String(segment + 1)}`,
    span
      ? `${clock(span.startSec)} to ${clock(span.startSec + span.durationSec)}`
      : null,
    formatByteCount(bytes),
    span || writing ? null : "may end early",
    unplaced ? "sent, not in the project yet" : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

function rowsOf(
  list: VideoCopyList | null,
  pressed: ReadonlyMap<string, Pressed>,
) {
  const rows = new Map<string, VideoCopy>(
    list?.copies.map((copy) => [copy.key, copy]),
  );
  for (const [key, row] of pressed) {
    const placed = list?.sent.has(key) || row.outcome === "sent";
    const copy =
      rows.get(key) ?? (placed || row.outcome === "gone" ? row.copy : null);
    if (copy) rows.set(key, placed ? { ...copy, unplaced: false } : copy);
  }
  return [...rows.values()].sort(
    (a, b) =>
      (a.recording ?? 0) - (b.recording ?? 0) ||
      a.take - b.take ||
      a.segment - b.segment,
  );
}

export function VideoCopies({
  load,
  version,
  place,
  startOpen = false,
}: VideoCopiesProps) {
  const [list, setList] = useState<VideoCopyList | null>(null);
  const [unread, setUnread] = useState(false);
  const [round, setRound] = useState(0);
  const [missed, setMissed] = useState(0);
  const [refocus, setRefocus] = useState(0);
  const checkAsked = useRef(false);
  const checkButton = useRef<HTMLButtonElement>(null);
  const landing = useRef<HTMLElement | null>(null);
  const land = (node: HTMLElement | null) => {
    landing.current = node;
  };
  const [pressed, setPressed] = useState<ReadonlyMap<string, Pressed>>(
    () => new Map(),
  );
  const [said, setSaid] = useState<string | null>(null);
  const [open, setOpen] = useState(false);
  const [autoOpened, setAutoOpened] = useState(false);
  const preparing = useRef(false);
  const [busy, setBusy] = useState(false);
  if (startOpen && !autoOpened) {
    setAutoOpened(true);
    setOpen(true);
  }

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    load(signal).then(
      (next) => {
        if (signal.aborted) return;
        if (!next.complete && checkAsked.current) setMissed((n) => n + 1);
        checkAsked.current = false;
        const onCheck =
          checkButton.current !== null &&
          document.activeElement === checkButton.current;
        if (next.complete && onCheck) setRefocus((n) => n + 1);
        setList(next);
        setUnread(!next.complete);
        setPressed((rows) => {
          const unsent = new Map(rows);
          for (const { key } of next.copies) {
            const row = unsent.get(key);
            if (row && SPENT.has(row.outcome)) {
              unsent.set(key, { ...row, outcome: "idle" });
            }
          }
          return unsent;
        });
      },
      () => {
        if (signal.aborted) return;
        if (checkAsked.current) setMissed((n) => n + 1);
        checkAsked.current = false;
        setUnread(true);
      },
    );
    return () => controller.abort();
  }, [load, version, round]);

  useLayoutEffect(() => {
    if (refocus) landing.current?.focus();
  }, [refocus]);

  const writing = list?.copies.some((copy) => copy.writing) ?? false;
  useEffect(() => {
    if (!writing) return;
    const timer = setTimeout(() => setRound((n) => n + 1), REREAD_MS);
    return () => clearTimeout(timer);
  }, [writing, list]);

  const note = (copy: VideoCopy, outcome: Outcome) => {
    setSaid(copy.key);
    setPressed((rows) => {
      const handed =
        outcome === "downloaded" ||
        outcome === "shared" ||
        (rows.get(copy.key)?.handed ?? false);
      return new Map(rows).set(copy.key, { copy, outcome, handed });
    });
  };

  const handOver = async (copy: VideoCopy): Promise<Outcome> => {
    const opened = await copy.open();
    if (opened.kind !== "ready") return opened.kind;
    try {
      const result = await shareOrSave({
        blob: opened.blob,
        filename: videoCopyName(copy),
        type: "video/mp4",
        revokeAfterMs: opened.holdMs,
      });
      if (result.kind !== "cancelled") return result.kind;
      opened.release();
      return "idle";
    } catch (error) {
      opened.release();
      throw error;
    }
  };

  const press = async (copy: VideoCopy) => {
    if (preparing.current) return;
    preparing.current = true;
    setBusy(true);
    note(copy, "preparing");
    const outcome = await handOver(copy).catch((): Outcome => "failed");
    preparing.current = false;
    setBusy(false);
    note(copy, outcome);
  };

  const rows = rowsOf(list, pressed);
  const idle = rows.length === 0 && !unread && !refocus;

  const outcomeOf = (copy: VideoCopy): Outcome =>
    list?.sent.has(copy.key)
      ? "sent"
      : (pressed.get(copy.key)?.outcome ?? "idle");
  const waiting = rows.filter((copy) => !SPENT.has(outcomeOf(copy)));
  const title = waiting.some((copy) => copy.unplaced)
    ? "Video to save from this device"
    : "Unsent video on this device";
  const heading =
    waiting.length === 0
      ? "Video parts"
      : `${title} (${String(waiting.length)} ${waiting.length === 1 ? "part" : "parts"})`;
  const saidRow = rows.find((copy) => copy.key === said);

  const body = (
    <>
      <p className="video-copies-text">
        Save a copy in case the host needs it. The copy has no sound.
      </p>
      <p className="video-copies-text">
        Each copy needs its own free space on this device.
      </p>
      <ul className="video-copies-list">
        {rows.map((copy) => {
          const outcome = outcomeOf(copy);
          const handed = pressed.get(copy.key)?.handed ?? false;
          const waiting = outcome === "preparing";
          const spent = SPENT.has(outcome);
          const piece = `take ${String(copy.take + 1)}, part ${String(copy.segment + 1)}`;
          const name = copy.recording
            ? `recording ${String(copy.recording)}, ${piece}`
            : piece;
          return (
            <li key={copy.key} className="video-copies-row">
              <span className="video-copies-part">{partLine(copy)}</span>
              {copy.writing ? (
                <span className="video-copies-text">Finishing this part…</span>
              ) : (
                <Button
                  aria-label={
                    waiting
                      ? undefined
                      : handed
                        ? `Save again: ${name}`
                        : `Save a copy of ${name}`
                  }
                  aria-disabled={busy || spent || undefined}
                  aria-busy={busy || undefined}
                  onClick={spent ? undefined : () => void press(copy)}
                >
                  {waiting
                    ? "Preparing…"
                    : handed
                      ? "Save again"
                      : "Save a copy"}
                </Button>
              )}
              {MESSAGES[outcome] ? (
                <p className="video-copies-note">{MESSAGES[outcome]}</p>
              ) : null}
            </li>
          );
        })}
      </ul>
    </>
  );

  return (
    <div className={idle ? "sr-only" : "video-copies"}>
      {rows.length === 0 ? null : place === "room" ? (
        <details
          open={open}
          onToggle={(event) => setOpen(event.currentTarget.open)}
        >
          <summary ref={land} className="video-copies-heading">
            {heading}
          </summary>
          {body}
        </details>
      ) : (
        <section>
          <h2 ref={land} tabIndex={-1} className="video-copies-heading">
            {heading}
          </h2>
          {body}
        </section>
      )}
      {idle ? null : (
        <p className="sr-only" role="status">
          {saidRow ? MESSAGES[outcomeOf(saidRow)] : ""}
        </p>
      )}
      <div className={unread ? "video-copies-unread" : "sr-only"}>
        <div aria-live="polite">
          {unread ? (
            <p key={missed} className="video-copies-text">
              We couldn't read all the video on this device.
            </p>
          ) : null}
        </div>
        {unread ? (
          <Button
            ref={checkButton}
            onClick={() => {
              checkAsked.current = true;
              setRound((n) => n + 1);
            }}
          >
            Check again
          </Button>
        ) : null}
      </div>
      {rows.length === 0 && !unread && refocus ? (
        <p ref={land} tabIndex={-1} className="video-copies-text">
          There's no video to save from this device.
        </p>
      ) : null}
    </div>
  );
}

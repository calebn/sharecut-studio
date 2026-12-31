import { type ReactNode, useEffect, useId, useRef } from "react";
import { Button } from "../ui";
import {
  BUSY_REASON,
  gateProps,
  unavailableReason,
  useDisabledReasonNote,
} from "../ui/disabledReason";
import { tip } from "../ui/tip";
import { RecordButton, type RecordButtonProps } from "./RecordButton";
import { SystemIcon } from "./SystemIcon";
import { useFocusRescue } from "./useFocusRescue";
import { usePressHint } from "./usePressHint";
import { DockLabel, VerbButton } from "./VerbButton";
import { hintOf, verbOf } from "./verbDisplay";

export type DockSeat = "host" | "guest" | "producer";

export type LeaveExit = {
  leaveHeld?: string;
  leaveWarning?: string;
  leaveConfirm?: boolean;
};

/**
 * `status` replaces the secondaries after Stop. `done` is the same line over a
 * Done primary in place of Leave. `leaveHeld` is why the exit is held: it stays
 * pressable and a press shows the reason.
 */
export type RecordDockMode =
  | ({ kind: "controls" } & LeaveExit)
  | ({ kind: "status"; text: ReactNode; spoken?: boolean } & LeaveExit)
  | ({ kind: "done"; text: ReactNode } & LeaveExit);

const CONTROLS: RecordDockMode = { kind: "controls" };

const CONFIRM_HINT_MS = 5000;

export type RecordDockProps = {
  seat: DockSeat;
  /** Host only: the Record button's face and handlers. */
  record?: Pick<
    RecordButtonProps,
    | "face"
    | "busy"
    | "disabledReason"
    | "onStart"
    | "onStop"
    | "onAskStop"
    | "covered"
    | "startPrompt"
  >;
  muted?: boolean;
  /** Comment is hidden until a take is live; a waiting room has nothing to mark. */
  showComment?: boolean;
  /** Unread comments, shown as a count on the Comments button. */
  unreadNotes?: number;
  /** False drops the Comments toggle where another control already opens the list. */
  notes?: boolean;
  /** Prints a word under each round control, for a dock with no tooltips to hover. */
  labelled?: boolean;
  notesOpen?: boolean;
  dock?: RecordDockMode;
  /** The Done primary's handler, shown when `dock` is `done`. */
  onDone?: () => void;
  onMute?: () => void;
  onComment?: () => void;
  onPause?: () => void;
  /** Host only: Stop beside Resume while a take is paused. */
  onStop?: () => void;
  onNotes?: () => void;
  onMore?: () => void;
  onLeave?: () => void;
};

/**
 * The Record stage's Action bar in its transport form: centred round buttons, 48 px
 * secondaries around one 64 px primary, 16 px apart. Leave or More sits 24 px away at
 * the far right, pulled closer under 40rem. The primary is Record for the host, Mute
 * for a guest and Comment for a producer, so the most frequent act is always under
 * the thumb.
 */
export function RecordDock({
  seat,
  record,
  muted = false,
  showComment = true,
  unreadNotes = 0,
  notes: showNotes = true,
  labelled = false,
  notesOpen = false,
  dock = CONTROLS,
  onDone,
  onMute,
  onComment,
  onPause,
  onStop,
  onNotes,
  onMore,
  onLeave,
}: RecordDockProps) {
  const { leaveHeld, leaveWarning, leaveConfirm } = dock;
  const { shown: heldShown, show: showHeld, hide: hideHeld } = usePressHint();
  const {
    shown: confirmShown,
    show: showConfirm,
    hide: hideConfirm,
  } = usePressHint(CONFIRM_HINT_MS);
  const { shown: openedShown, show: showOpened } =
    usePressHint(CONFIRM_HINT_MS);
  const hintId = useId();
  const leaveNote = leaveHeld ?? leaveWarning;
  const wasHeld = useRef(!!leaveHeld);
  useEffect(() => {
    if (!leaveHeld) hideHeld();
    if (leaveHeld || !leaveConfirm) hideConfirm();
    if (wasHeld.current && !leaveHeld && leaveWarning) showOpened();
    wasHeld.current = !!leaveHeld;
  }, [
    leaveHeld,
    leaveConfirm,
    leaveWarning,
    hideHeld,
    hideConfirm,
    showOpened,
  ]);
  const hintShown = leaveHeld ? heldShown : leaveConfirm && confirmShown;
  const openingLine =
    leaveConfirm && leaveWarning
      ? `Leave is available. ${leaveWarning}`
      : leaveWarning;
  const spokenLine = hintShown
    ? leaveNote
    : openedShown && !leaveHeld
      ? openingLine
      : undefined;
  const exit = (onExit?: () => void, idleTip?: string) => ({
    ...tip(leaveNote ?? idleTip, {
      "aria-describedby": leaveNote ? hintId : undefined,
    }),
    "aria-disabled": leaveHeld ? true : undefined,
    onClick: leaveHeld
      ? showHeld
      : leaveConfirm
        ? () => (confirmShown ? onExit?.() : showConfirm())
        : onExit,
  });
  const recordReason =
    seat === "host"
      ? (unavailableReason(record?.disabledReason) ??
        (record?.busy ? BUSY_REASON : undefined))
      : undefined;
  const reasonNote = useDisabledReasonNote(recordReason, "sys-dock-reason");
  const dockRef = useRef<HTMLDivElement>(null);
  useFocusRescue(dockRef, (target) => {
    // A pointer's focus shows no ring, so its press leaves none behind either.
    if (!target.matches(":focus-visible")) return () => null;
    const transport = target.closest(
      '.sys-record, [data-slot="pause"], [data-slot="stop"]',
    );
    return () =>
      (transport &&
        dockRef.current?.querySelector<HTMLElement>(".sys-record-btn")) ||
      dockRef.current?.querySelector<HTMLElement>(".sys-dock-far button");
  });
  const word = (text: string) =>
    labelled ? <DockLabel>{text}</DockLabel> : null;
  const mute = (
    <button
      type="button"
      className={`sys-dock-btn${seat === "guest" ? " sys-dock-btn--primary" : ""}`}
      data-slot="mute"
      aria-label={muted ? "Unmute" : "Mute"}
      onClick={onMute}
      {...tip(`${muted ? "Unmute" : "Mute"}${hintOf(verbOf("mute"))}`)}
    >
      <SystemIcon
        name={muted ? "mic-off" : "mic"}
        size={seat === "guest" ? 24 : 20}
      />
      {word(muted ? "Unmute" : "Mute")}
    </button>
  );
  const comment = showComment ? (
    <VerbButton
      verb="comment"
      data-slot="comment"
      className={
        seat === "producer"
          ? "sys-dock-btn sys-dock-btn--primary"
          : "sys-dock-btn"
      }
      size={seat === "producer" ? 24 : 20}
      caption={labelled ? "Comment" : undefined}
      onClick={onComment}
    />
  ) : null;
  const notes = showNotes ? (
    <button
      type="button"
      className="sys-dock-btn sys-dock-notes"
      data-slot="notes"
      aria-label={
        unreadNotes > 0 ? `Comments, ${unreadNotes} unread` : "Comments"
      }
      aria-pressed={notesOpen}
      onClick={onNotes}
      {...tip("Comments")}
    >
      <SystemIcon name="panel-right" size={20} />
      {unreadNotes > 0 ? (
        <span className="sys-dock-badge" aria-hidden="true">
          {unreadNotes}
        </span>
      ) : null}
    </button>
  ) : null;

  let center: ReactNode;
  if (dock.kind !== "controls") {
    center = (
      <>
        <div
          className="sys-dock-status"
          aria-hidden={(dock.kind === "status" && dock.spoken) || undefined}
        >
          {dock.text}
        </div>
        {dock.kind === "done" ? notes : null}
      </>
    );
  } else if (seat === "host") {
    // The host dock is whole without a record prop; only the Record button and
    // its Pause depend on it.
    center = (
      <>
        {mute}
        {comment}
        {record ? (
          <RecordButton
            {...record}
            words={labelled}
            describedBy={reasonNote.describedBy["aria-describedby"]}
          />
        ) : null}
        {record?.face === "live" ? (
          <VerbButton
            verb="pauseTake"
            data-slot="pause"
            className="sys-dock-btn"
            size={20}
            caption={labelled ? "Pause" : undefined}
            onClick={onPause}
          />
        ) : null}
        {record?.face === "paused" ? (
          <VerbButton
            verb="stopTake"
            data-slot="stop"
            className="sys-dock-btn"
            size={20}
            caption={labelled ? "Stop" : undefined}
            {...gateProps(record.busy ? BUSY_REASON : undefined, {
              onClick: onStop,
              ...(record.busy ? reasonNote.describedBy : {}),
            })}
            tip={record.busy ? BUSY_REASON : undefined}
          />
        ) : null}
        {notes}
      </>
    );
  } else if (seat === "guest") {
    center = (
      <>
        {mute}
        {comment}
        {notes}
      </>
    );
  } else {
    center = (
      <>
        {comment}
        {notes}
      </>
    );
  }

  return (
    <div
      ref={dockRef}
      className="sys-dock"
      data-seat={seat}
      data-labelled={labelled ? "" : undefined}
      // A take that cannot start, not one waiting on a command: only this may move Record.
      data-blocked={
        seat === "host" && unavailableReason(record?.disabledReason)
          ? ""
          : undefined
      }
      role="group"
      aria-label="Recording controls"
    >
      {dock.kind === "controls" ? reasonNote.note : null}
      {seat === "host" ? (
        <p className="sr-only" role="status">
          {dock.kind === "controls" && record?.busy ? recordReason : undefined}
        </p>
      ) : null}
      <div className="sys-dock-center">{center}</div>
      <div className="sys-dock-far">
        {seat === "host" ? (
          <VerbButton
            verb="more"
            data-slot="more"
            className="sys-dock-btn"
            size={20}
            caption={labelled ? "More" : undefined}
            onClick={onMore}
          />
        ) : dock.kind === "done" ? (
          <Button variant="primary" className="sys-dock-done" {...exit(onDone)}>
            Done
          </Button>
        ) : (
          <button
            type="button"
            className="sys-dock-btn"
            aria-label="Leave room"
            {...exit(onLeave, "Leave room")}
          >
            <SystemIcon name="door-open" size={20} />
            {word("Leave")}
          </button>
        )}
      </div>
      {leaveNote && seat !== "host" ? (
        <>
          <span
            id={hintId}
            className="sys-dock-hint"
            data-shown={
              hintShown || (!!leaveWarning && !leaveConfirm) || undefined
            }
          >
            {leaveNote}
          </span>
          <p className="sr-only" role="status">
            {spokenLine}
          </p>
        </>
      ) : null}
    </div>
  );
}

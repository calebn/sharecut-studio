import {
  type ComponentProps,
  type ReactNode,
  type Ref,
  useEffect,
  useRef,
  useState,
} from "react";
import { pointerKindFromPointerType } from "../../hooks/usePointerType";
import type { RecordSessionSummary } from "../../record";
import type { ShellBreakpoint } from "../../state/types";
import { RoomView, type RoomViewProps } from "../../system/RoomView";
import type { RoomPhase } from "../../system/roomPhase";
import { Button, type ButtonVariant } from "../../ui";
import {
  EndedSessionCard,
  type EndedSessionCardProps,
} from "./EndedSessionCard";
import { HostBody } from "./HostBody";
import type { HostState, LoadFailure } from "./hostModels";
import { InboxGroup, type InboxGroupProps } from "./InboxGroup";
import { LiveRoomToneAsks } from "./LiveRoomToneAsks";
import { LiveRoomVideo } from "./LiveRoomVideo";
import { PendingTargetNote } from "./PendingTargetNote";

/** A screen-reader-only note; a new key makes the live region speak it again. */
export type SrNote = { key: string; text: string };

export type RecordNotice = {
  key?: string;
  text: string;
  /** Its text keeps changing, so it isn't read aloud; an `SrNote` says it once. */
  quiet?: boolean;
  action?: {
    label: string;
    ariaLabel?: string;
    variant?: ButtonVariant;
    onClick: () => void;
  };
  onHoverChange?: (hovered: boolean) => void;
  onFocusChange?: (focused: boolean) => void;
};

export type RecordLookup = "checking" | "none" | "found" | "failed";

export type RecordStageViewProps = {
  shell: ShellBreakpoint;
  state: HostState;
  failure?: LoadFailure | null;
  lookup: RecordLookup;
  busy: boolean;
  hydrateError: string | null;
  transportError: string | null;
  room: RoomViewProps | null;
  /** The open room's camera video strip. */
  video?: Pick<
    ComponentProps<typeof LiveRoomVideo>,
    "sessionId" | "videoEnabled"
  >;
  lastSession?: RecordSessionSummary | null;
  /** The session feed's time. */
  now: number;
  /** Ended sessions to show as cards; when omitted, falls back to `lastSession` when no room is open. */
  endedCards?: readonly EndedSessionCardProps[];
  /** Stored recordings no card carries; shown below the cards. */
  inbox?: InboxGroupProps;
  trackNames?: ReadonlyMap<string, string>;
  tracks?: EndedSessionCardProps["tracks"];
  movable?: EndedSessionCardProps["movable"];
  remapBusy?: boolean;
  onRemap?: EndedSessionCardProps["onRemap"];
  onNewTrack?: EndedSessionCardProps["onNewTrack"];
  onEdit?: EndedSessionCardProps["onEdit"];
  onReviewPickup?: EndedSessionCardProps["onReviewPickup"];
  onRename?: EndedSessionCardProps["onRename"];
  hasClips?: boolean;
  notices: readonly RecordNotice[];
  srNotes: readonly SrNote[];
  storage?: ReactNode;
  more?: ReactNode;
  scrollRef?: Ref<HTMLDivElement>;
  onCreateRoom: () => void;
  onCreateSoloRoom?: () => void;
  onCheckAgain: () => void;
};

const NO_TRACK_NAMES: ReadonlyMap<string, string> = new Map();

function createLabel(last: RecordSessionSummary | null | undefined): string {
  return last?.number == null
    ? "Create record room"
    : `Start Session ${last.number + 1}`;
}

function EmptyRoom({
  lookup,
  lastSession,
  now,
  endedCards,
  inbox,
  trackNames,
  tracks,
  movable,
  remapBusy,
  onRemap,
  onNewTrack,
  onEdit,
  onReviewPickup,
  onRename,
  hasClips,
  busy,
  hydrateError,
  transportError,
  onCreateRoom,
  onCreateSoloRoom,
  onCheckAgain,
}: Pick<
  RecordStageViewProps,
  | "lookup"
  | "lastSession"
  | "now"
  | "endedCards"
  | "inbox"
  | "trackNames"
  | "tracks"
  | "movable"
  | "remapBusy"
  | "onRemap"
  | "onNewTrack"
  | "onEdit"
  | "onReviewPickup"
  | "onRename"
  | "hasClips"
  | "busy"
  | "hydrateError"
  | "transportError"
  | "onCreateRoom"
  | "onCreateSoloRoom"
  | "onCheckAgain"
>) {
  const failure = transportError ? (
    <p className="stage-host-note" role="status">
      {transportError}
    </p>
  ) : null;
  if (lookup === "none") {
    const cards: readonly EndedSessionCardProps[] =
      endedCards !== undefined
        ? endedCards
        : lastSession
          ? [
              {
                session: lastSession,
                now,
                trackNames: trackNames ?? NO_TRACK_NAMES,
                tracks,
                movable,
                busy: remapBusy,
                onRemap,
                onNewTrack,
                onEdit,
                onReviewPickup,
                onRename,
                hasClips,
              },
            ]
          : [];
    return (
      <>
        <PendingTargetNote />
        {cards.map((card) => (
          <EndedSessionCard
            key={card.session.session_id}
            inboxCheckedAt={inbox?.checkedAt}
            {...card}
          />
        ))}
        {inbox ? <InboxGroup {...inbox} /> : null}
        <section
          className="stage-host-section stage-host-record-empty"
          aria-labelledby="record-room"
        >
          <h2 id="record-room" className="stage-host-title">
            No record room yet
          </h2>
          <p className="stage-host-note">
            {onCreateSoloRoom
              ? "Create record room also copies a guest link you can send."
              : "Creating one copies a guest link you can send."}
          </p>
          {failure}
          <div className="stage-host-actions">
            {onCreateSoloRoom ? (
              <Button
                variant="primary"
                aria-disabled={busy || undefined}
                onClick={onCreateSoloRoom}
              >
                Record without a guest
              </Button>
            ) : null}
            <Button
              variant={onCreateSoloRoom ? "default" : "primary"}
              aria-disabled={busy || undefined}
              onClick={onCreateRoom}
            >
              {createLabel(lastSession)}
            </Button>
          </div>
        </section>
      </>
    );
  }
  if (lookup === "failed") {
    return (
      <section
        className="stage-host-section stage-host-record-empty"
        aria-labelledby="record-room"
      >
        <h2 id="record-room" className="stage-host-title">
          Could not look up the record room
        </h2>
        {hydrateError ? (
          <p className="stage-host-note" role="status">
            {hydrateError}
          </p>
        ) : null}
        {failure}
        <div className="stage-host-actions">
          <Button aria-disabled={busy || undefined} onClick={onCheckAgain}>
            Check again
          </Button>
        </div>
      </section>
    );
  }
  return (
    <div className="stage-host-record-empty">
      <p className="stage-host-note" role="status">
        Looking for a record room…
      </p>
      {failure}
    </div>
  );
}

function RecordNoticeRow({
  text,
  quiet,
  action,
  onHoverChange,
  onFocusChange,
}: Omit<RecordNotice, "key">) {
  const rowRef = useRef<HTMLParagraphElement>(null);
  const hoverRef = useRef(onHoverChange);
  const focusRef = useRef(onFocusChange);
  useEffect(() => {
    hoverRef.current = onHoverChange;
  }, [onHoverChange]);
  useEffect(() => {
    focusRef.current = onFocusChange;
  }, [onFocusChange]);
  const trackHover = onHoverChange !== undefined;
  useEffect(() => {
    const el = rowRef.current;
    if (!el || !trackHover) return;
    const enter = (event: PointerEvent) => {
      if (pointerKindFromPointerType(event.pointerType) !== "coarse") {
        hoverRef.current?.(true);
      }
    };
    const leave = (event: PointerEvent) => {
      if (pointerKindFromPointerType(event.pointerType) !== "coarse") {
        hoverRef.current?.(false);
      }
    };
    el.addEventListener("pointerenter", enter);
    el.addEventListener("pointerleave", leave);
    return () => {
      el.removeEventListener("pointerenter", enter);
      el.removeEventListener("pointerleave", leave);
      hoverRef.current?.(false);
    };
  }, [trackHover]);
  const trackFocus = onFocusChange !== undefined;
  useEffect(() => {
    if (!trackFocus) return;
    return () => {
      focusRef.current?.(false);
    };
  }, [trackFocus]);

  return (
    <p
      ref={rowRef}
      className="stage-host-note"
      aria-live={quiet ? "off" : undefined}
    >
      <span>{text}</span>
      {action ? (
        <Button
          variant={action.variant}
          aria-label={action.ariaLabel}
          onFocus={onFocusChange ? () => onFocusChange(true) : undefined}
          onBlur={onFocusChange ? () => onFocusChange(false) : undefined}
          onClick={action.onClick}
        >
          {action.label}
        </Button>
      ) : null}
    </p>
  );
}

/** Where the take is; saving progress and a lost connection do not move it. */
function takeStep(kind: RoomPhase["kind"] | undefined, last: string): string {
  if (kind === "reconnecting") return last;
  return kind === "preroll" || kind === "live" || kind === "paused"
    ? kind
    : "idle";
}

export function RecordStageView({
  shell,
  state,
  failure,
  lookup,
  busy,
  hydrateError,
  transportError,
  room,
  video,
  lastSession,
  now,
  endedCards,
  inbox,
  trackNames,
  tracks,
  movable,
  remapBusy,
  onRemap,
  onNewTrack,
  onEdit,
  onReviewPickup,
  onRename,
  hasClips,
  notices,
  srNotes,
  storage,
  more,
  scrollRef,
  onCreateRoom,
  onCreateSoloRoom,
  onCheckAgain,
}: RecordStageViewProps) {
  // Held by session, so the next room's strip starts closed.
  const [videoOpenFor, setVideoOpenFor] = useState<string | null>(null);
  // A phone has no height to spare: the strip shares the Comments bar's row
  // and its details open as a sheet.
  const phone = shell === "phone";
  const promptOpen = room?.startPrompt?.open === true;
  const phaseKind = room?.phase.kind;
  const [seen, setSeen] = useState(() => ({
    take: takeStep(phaseKind, "idle"),
    promptOpen,
    phone,
  }));
  const take = takeStep(phaseKind, seen.take);
  // Buttons, held keys and shortcuts all change one of these, so the phone's
  // sheet closes here and does not come back by itself.
  if (
    seen.take !== take ||
    seen.promptOpen !== promptOpen ||
    seen.phone !== phone
  ) {
    setSeen({ take, promptOpen, phone });
    // A desktop panel left open must not turn into a sheet on narrowing.
    if (phone && (seen.take !== take || promptOpen || !seen.phone))
      setVideoOpenFor(null);
  }
  const videoOpen =
    video !== undefined &&
    video.videoEnabled &&
    videoOpenFor === video.sessionId &&
    !(phone && promptOpen);
  const strip = video ? (
    <LiveRoomVideo
      {...video}
      sheet={phone}
      open={videoOpen}
      onOpenChange={(open) => {
        // Over the start question the press also answers Wait, like Comments.
        if (open && phone && promptOpen) room?.startPrompt?.onWait();
        setVideoOpenFor(open ? video.sessionId : null);
      }}
    />
  ) : null;
  return (
    <HostBody
      stage="record"
      shell={shell}
      state={state}
      failure={failure}
      scrollRef={scrollRef}
    >
      {room ? (
        <>
          <div className="stage-host-record-live">
            <div className="stage-host-record-notices" aria-live="polite">
              {notices.map(({ key, ...row }) => (
                <RecordNoticeRow key={key ?? row.text} {...row} />
              ))}
              {srNotes.map(({ key, text }) => (
                <p key={key} className="sr-only">
                  {text}
                </p>
              ))}
              {storage}
            </div>
            <RoomView
              {...room}
              embedded
              alertsInFrame
              stageSheet={{
                open: phone && videoOpen,
                onDismiss: () => setVideoOpenFor(null),
              }}
              footer={phone && video?.videoEnabled ? strip : undefined}
            />
            <LiveRoomToneAsks busy={busy} />
            {phone ? null : strip}
          </div>
          {endedCards && endedCards.length > 0
            ? endedCards.map((card) => (
                <EndedSessionCard
                  key={card.session.session_id}
                  inboxCheckedAt={inbox?.checkedAt}
                  {...card}
                />
              ))
            : null}
          {inbox ? <InboxGroup {...inbox} /> : null}
          {more}
        </>
      ) : (
        <EmptyRoom
          lookup={lookup}
          lastSession={lastSession}
          now={now}
          endedCards={endedCards}
          inbox={inbox}
          trackNames={trackNames}
          tracks={tracks}
          movable={movable}
          remapBusy={remapBusy}
          onRemap={onRemap}
          onNewTrack={onNewTrack}
          onEdit={onEdit}
          onReviewPickup={onReviewPickup}
          onRename={onRename}
          hasClips={hasClips}
          busy={busy}
          hydrateError={hydrateError}
          transportError={transportError}
          onCreateRoom={onCreateRoom}
          onCreateSoloRoom={onCreateSoloRoom}
          onCheckAgain={onCheckAgain}
        />
      )}
    </HostBody>
  );
}

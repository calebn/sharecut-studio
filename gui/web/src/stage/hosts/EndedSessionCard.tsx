import {
  type ComponentProps,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import {
  canAddBack,
  canOfferLink,
  HOST_PARTICIPANT_ID,
  inboxLines,
  isPlacementConflict,
  LATE_PLACEMENT_NOTE,
  type LandConflictMode,
  RECOVERY_LABEL,
  type RecordSessionParticipant,
  type RecordSessionSummary,
  recordedUntilLines,
  recoveryDetail,
  recoveryName,
  removedInboxLines,
  removedName,
  removedPersonLabel,
  roomToneAskOf,
  type ShownStatus,
  sessionVideoLines,
  shownStatus,
  showsRecoveryStatus,
  type UnusedGroup,
  unusedVideoGroups,
} from "../../record";
import { reachOf } from "../../stages/deliver/shareLogic";
import { ONLINE_SHARING_GUIDE_URL } from "../../stages/deliver/tunnelStatusCopy";
import { SessionGroup } from "../../system/SessionGroup";
import type { TunnelStatus } from "../../types/tunnel";
import {
  Button,
  InlineConfirm,
  Menu,
  MenuItem,
  MenuSection,
  MenuSeparator,
  Pill,
  type PillTone,
  ToggleButton,
} from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { RoomToneAskRow } from "../edit/RoomToneAskRow";
import { localOnlyNoteOf } from "../frame/invite/inviteLogic";
import { focusPast } from "./focusPast";
import { InboxCheckedLine, InboxLines } from "./InboxLines";
import { StopAddingAudio } from "./StopAddingAudio";
import { UnusedVideoRow } from "./UnusedVideoRows";

const DATE = new Intl.DateTimeFormat("en-GB", {
  weekday: "short",
  day: "numeric",
  month: "short",
});

function clock(ms: number): string {
  const total = Math.max(0, Math.round(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

/** The longest session name the server keeps. */
const SESSION_NAME_MAX = 80;

function heading({
  number,
  name: given,
  ended_at,
}: RecordSessionSummary): string {
  if (given) {
    return given;
  }
  const name = number === null ? "Last session" : `Session ${number}`;
  const when = ended_at ? new Date(ended_at) : null;
  return when && !Number.isNaN(when.getTime())
    ? `${name} · ${DATE.format(when)}`
    : name;
}

function totalClock({ takes }: RecordSessionSummary): string {
  return clock(takes.reduce((sum, t) => sum + t.recording_ms, 0));
}

function recoveryTone(status: ShownStatus): PillTone {
  switch (status) {
    case "received":
    case "takes_received":
      return "ok";
    case "sending":
    case "undone":
      return "neutral";
    case "incomplete":
    case "needs_attention":
    case "not_recorded":
    case "not_confirmed":
    case "room_tone_waiting":
      return "warning";
  }
}

function participantIsLocalOnly(
  person: RecordSessionParticipant,
  tunnel: TunnelStatus | null | undefined,
  now: number,
): boolean {
  if (!canOfferLink(person, now)) {
    return false;
  }
  const url =
    person.recovery_link?.url ??
    (tunnel?.state === "not_set_up" && typeof window !== "undefined"
      ? window.location.href
      : null);
  return reachOf(tunnel, url) === "network";
}

type VideoSegments = UnusedGroup["segments"];

type PersonVideoActions = {
  onAdd?: (
    participantId: string,
    name: string,
    segments: VideoSegments,
  ) => void;
  onDelete?: (
    participantId: string,
    name: string,
    segments: VideoSegments,
  ) => void;
  onShow?: (
    participantId: string,
    name: string,
    segments: VideoSegments,
  ) => void;
};

function PersonLines({
  participantId,
  name,
  busy,
  actions: { onAdd, onDelete, onShow },
  recorded_until,
  video,
  takes,
  own = false,
}: Pick<RecordSessionParticipant, "recorded_until" | "video"> & {
  participantId: string;
  name: string;
  busy: boolean;
  actions: PersonVideoActions;
  takes: number;
  own?: boolean;
}) {
  const bound = (act: PersonVideoActions["onAdd"]) =>
    act && ((segments: VideoSegments) => act(participantId, name, segments));
  return (
    <>
      {[
        ...recordedUntilLines(recorded_until),
        ...sessionVideoLines(video, { takes, own, unused: false }),
      ].map((line) => (
        <p key={line} className="stage-host-note stage-host-participant-detail">
          {line}
        </p>
      ))}
      {unusedVideoGroups(video, { own }).map((group) => (
        <UnusedVideoRow
          key={group.kind}
          name={name}
          group={group}
          busy={busy}
          onAdd={bound(onAdd)}
          onDelete={bound(onDelete)}
          onShow={bound(onShow)}
        />
      ))}
    </>
  );
}

/**
 * The recovery button can leave while it has focus (the audio arrived, or the
 * stored copy passed its date): focus then moves to the card, not to the page.
 */
function RecoveryLinkButton(props: ComponentProps<typeof Button>) {
  const ref = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const button = ref.current;
    return () => {
      if (button && button === document.activeElement) {
        button.closest("section")?.focus();
      }
    };
  }, []);
  return <Button ref={ref} {...props} />;
}

export type EndedSessionCardProps = {
  session: RecordSessionSummary;
  /** The feed's time: a line or a link goes when its copy's date passes. */
  now: number;
  /** When the guest inbox was last checked, shown when someone has a line about it. */
  inboxCheckedAt?: string | null;
  trackNames: ReadonlyMap<string, string>;
  /** The project's tracks, offered by each participant's change menu. */
  tracks?: readonly { id: string; label: string }[];
  /** Participants whose clips were found on the timeline; only they get a menu. */
  movable?: ReadonlySet<string>;
  /** A track change is in flight: the menus stay shut. */
  busy?: boolean;
  onRemap?: (participantId: string, trackId: string) => void;
  /** Offers "New track" at the foot of each menu; works with a single project track. */
  onNewTrack?: (participantId: string) => void;
  /** Edit hand-off; the primary button shows only for a landed session with clips on the timeline. */
  onEdit?: () => void;
  hasClips?: boolean;
  /** A session suggestion for this session waits in Review; its primary replaces Edit. */
  onReviewPickup?: () => void;
  /** Saves the session's name; an empty name clears it. Offered for a landed, numbered session only. */
  onRename?: (name: string) => void;
  /** Host online-sharing state; warns when a recovery link only works on this network. */
  tunnel?: TunnelStatus | null;
  tunnelPending?: boolean;
  /** Participant currently running a recovery action (copy/revoke/land). */
  recoveryBusyId?: string | null;
  /** Ready-to-send recovery text by participant when clipboard write was blocked. */
  manualCopyByParticipant?: Readonly<Record<string, string>>;
  onCopyRecoveryLink?: (participantId: string) => void;
  onRevokeRecoveryLink?: (participantId: string) => void;
  onResolveConflict?: (participantId: string, mode: LandConflictMode) => void;
  /** Adds no more audio from a removed guest. */
  onStopAddingAudio?: (participantId: string, name: string) => void;
  /** Hides a card that shows only for its missing camera video. */
  onDismiss?: () => void;
  /** Camera video the project does not use: put it on the timeline. */
  onAddVideo?: PersonVideoActions["onAdd"];
  onDeleteVideo?: PersonVideoActions["onDelete"];
  onShowVideo?: PersonVideoActions["onShow"];
};

const NO_TRACKS: readonly { id: string; label: string }[] = [];

function TrackMenu({
  name,
  current,
  target,
  tracks,
  busy,
  onPick,
  onNewTrack,
}: {
  name: string;
  current: string | null;
  target: string;
  tracks: readonly { id: string; label: string }[];
  busy: boolean;
  onPick: (trackId: string) => void;
  onNewTrack?: () => void;
}) {
  const [open, setOpen] = useState(false);
  return (
    <Menu
      open={open}
      onOpenChange={setOpen}
      label={`Track for ${name}`}
      className="ui-menu-root stage-host-track-menu"
      trigger={(props) => (
        <Button
          {...props}
          aria-label={`Track for ${name}: ${target}`}
          aria-busy={busy || undefined}
          disabledReason={busy ? BUSY_REASON : undefined}
        >
          {target}
        </Button>
      )}
    >
      <MenuSection label="Move to track">
        {tracks.map((track) => (
          <ToggleButton
            key={track.id}
            quiet
            role="menuitemradio"
            tabIndex={-1}
            pressed={track.id === current}
            aria-checked={track.id === current}
            onClick={() => {
              setOpen(false);
              if (track.id !== current) {
                onPick(track.id);
              }
            }}
          >
            {track.label}
          </ToggleButton>
        ))}
        {onNewTrack ? (
          <>
            <MenuSeparator />
            <MenuItem
              onSelect={() => {
                setOpen(false);
                onNewTrack();
              }}
            >
              New track
            </MenuItem>
          </>
        ) : null}
      </MenuSection>
    </Menu>
  );
}

export function EndedSessionCard({
  session,
  now,
  inboxCheckedAt = null,
  trackNames,
  tracks = NO_TRACKS,
  movable,
  busy = false,
  onRemap,
  onNewTrack,
  onEdit,
  hasClips = false,
  onReviewPickup,
  onRename,
  tunnel,
  tunnelPending = false,
  recoveryBusyId = null,
  manualCopyByParticipant,
  onCopyRecoveryLink,
  onRevokeRecoveryLink,
  onResolveConflict,
  onStopAddingAudio,
  onDismiss,
  onAddVideo,
  onDeleteVideo,
  onShowVideo,
}: EndedSessionCardProps) {
  const videoActions = {
    onAdd: onAddVideo,
    onDelete: onDeleteVideo,
    onShow: onShowVideo,
  };
  const [reviewOpenId, setReviewOpenId] = useState<string | null>(null);
  const [confirmReplaceId, setConfirmReplaceId] = useState<string | null>(null);
  const baseId = useId();
  const localNoteId = `${baseId}-local-note`;

  const canRename = session.landed && session.number !== null && !!onRename;
  const handoff = onReviewPickup
    ? {
        stage: "review" as const,
        label: "Review pickup",
        onActivate: onReviewPickup,
      }
    : session.landed && hasClips && onEdit
      ? {
          stage: "edit" as const,
          label:
            session.number === null
              ? "Edit session"
              : `Edit Session ${session.number}`,
          onActivate: onEdit,
        }
      : undefined;

  const localOnly =
    !tunnelPending &&
    session.participants.some((p) => participantIsLocalOnly(p, tunnel, now));
  const stored = session.participants.map((p) => inboxLines(p, now));
  const removed = (session.removed_people ?? []).map((gone) => ({
    gone,
    lines: removedInboxLines(gone, now),
  }));

  return (
    <div className="stage-host-record-empty">
      <SessionGroup
        title={heading(session)}
        headingLevel={2}
        people={session.participants.length}
        takes={session.takes.length}
        duration={totalClock(session)}
        onRename={canRename ? onRename : undefined}
        name={session.name ?? ""}
        nameMaxLength={SESSION_NAME_MAX}
        renameDisabledReason={busy ? BUSY_REASON : undefined}
        handoff={handoff}
        handoffVariant="primary"
      >
        <ul className="stage-host-list">
          {session.participants.map((p, personIndex) => {
            const name = recoveryName(p);
            const several =
              session.landed &&
              p.track_id === null &&
              !!movable?.has(p.participant_id);
            const target = !session.landed
              ? null
              : several
                ? "Several tracks"
                : p.track_id === null
                  ? "New track"
                  : (trackNames.get(p.track_id) ?? "Track removed");
            const menu =
              target !== null &&
              !!onRemap &&
              (tracks.length > 1 || !!onNewTrack) &&
              movable?.has(p.participant_id);
            const showStatus = showsRecoveryStatus(p, now);
            const shown = shownStatus(p, now);
            const detail = recoveryDetail(p, now);
            const lines = stored[personIndex] ?? [];
            const lineId = (index: number) =>
              `${baseId}-inbox-${p.participant_id}-${index}`;
            const describedBy = [
              ...lines.flatMap((line, index) =>
                line.usesLink ? [lineId(index)] : [],
              ),
              ...(localOnly ? [localNoteId] : []),
            ].join(" ");
            const offerLink = canOfferLink(p, now) && !!onCopyRecoveryLink;
            const offerRevoke =
              p.role === "guest" &&
              p.recovery_link != null &&
              !!onRevokeRecoveryLink;
            const placementConflict =
              isPlacementConflict(p) && !!onResolveConflict;
            const retryLand =
              p.recovery_status === "needs_attention" &&
              !isPlacementConflict(p) &&
              !!onResolveConflict;
            const addBack =
              canAddBack(p) &&
              !placementConflict &&
              !retryLand &&
              !!onResolveConflict;
            const hasActions =
              offerLink ||
              offerRevoke ||
              placementConflict ||
              retryLand ||
              addBack;
            const rowBusy = busy || recoveryBusyId === p.participant_id;
            const reviewOpen =
              placementConflict && reviewOpenId === p.participant_id;
            const confirmingReplace =
              reviewOpen && confirmReplaceId === p.participant_id;
            const reviewPanelId = `${baseId}-review-${p.participant_id}`;
            const manualCopy = manualCopyByParticipant?.[p.participant_id];
            const roomToneAsk = roomToneAskOf(session.session_id, p);

            return (
              <li
                key={p.participant_id}
                className="stage-host-note stage-host-participant"
              >
                <div className="stage-host-participant-head">
                  <span>
                    {name}
                    {target === null ? null : (
                      <>
                        {" "}
                        <span aria-hidden="true">→</span>
                        <span className="sr-only"> to</span>{" "}
                        {menu ? (
                          <TrackMenu
                            name={name}
                            current={p.track_id}
                            target={target}
                            tracks={tracks}
                            busy={busy}
                            onPick={(trackId) =>
                              onRemap?.(p.participant_id, trackId)
                            }
                            onNewTrack={
                              onNewTrack
                                ? () => onNewTrack(p.participant_id)
                                : undefined
                            }
                          />
                        ) : (
                          target
                        )}
                      </>
                    )}
                  </span>
                  {showStatus ? (
                    <>
                      {" "}
                      <Pill tone={recoveryTone(shown)}>
                        {RECOVERY_LABEL[shown]}
                      </Pill>
                    </>
                  ) : null}
                </div>
                {detail ? (
                  <p className="stage-host-note stage-host-participant-detail">
                    {detail}
                  </p>
                ) : null}
                <InboxLines lines={lines} idFor={lineId} />
                <PersonLines
                  participantId={p.participant_id}
                  name={name}
                  busy={rowBusy}
                  actions={videoActions}
                  recorded_until={p.recorded_until}
                  video={p.video}
                  own={p.participant_id === HOST_PARTICIPANT_ID}
                  takes={session.takes.length}
                />
                {roomToneAsk ? (
                  <RoomToneAskRow
                    ask={roomToneAsk}
                    disabledReason={busy ? BUSY_REASON : undefined}
                  />
                ) : null}
                {hasActions ? (
                  <div className="stage-host-actions stage-host-participant-actions">
                    {offerLink ? (
                      <RecoveryLinkButton
                        aria-label={`Copy recovery link for ${name}`}
                        aria-describedby={describedBy || undefined}
                        aria-busy={rowBusy || undefined}
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onClick={() => onCopyRecoveryLink?.(p.participant_id)}
                      >
                        Copy recovery link
                      </RecoveryLinkButton>
                    ) : null}
                    {offerRevoke ? (
                      <Button
                        variant="danger"
                        aria-label={`Revoke link for ${name}`}
                        aria-busy={rowBusy || undefined}
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onClick={() => onRevokeRecoveryLink?.(p.participant_id)}
                      >
                        Revoke link
                      </Button>
                    ) : null}
                    {placementConflict ? (
                      <Button
                        aria-label={`Review ${name}'s recording`}
                        aria-expanded={reviewOpen}
                        aria-controls={reviewPanelId}
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onClick={() => {
                          setConfirmReplaceId(null);
                          setReviewOpenId((open) =>
                            open === p.participant_id ? null : p.participant_id,
                          );
                        }}
                      >
                        Review
                      </Button>
                    ) : null}
                    {retryLand ? (
                      <Button
                        aria-label={`Try placing ${name}'s recording again`}
                        aria-busy={rowBusy || undefined}
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onClick={() =>
                          onResolveConflict?.(p.participant_id, "skip")
                        }
                      >
                        Try placing again
                      </Button>
                    ) : null}
                    {addBack ? (
                      <Button
                        aria-label={`Add ${name}'s recording to the episode`}
                        aria-busy={rowBusy || undefined}
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onClick={() =>
                          onResolveConflict?.(p.participant_id, "skip")
                        }
                      >
                        Add to episode
                      </Button>
                    ) : null}
                  </div>
                ) : null}
                {manualCopy ? (
                  <div className="stage-host-recovery-manual">
                    <label
                      htmlFor={`${baseId}-manual-${p.participant_id}`}
                      className="stage-host-note"
                    >
                      Copy these instructions for {name}
                    </label>
                    <textarea
                      id={`${baseId}-manual-${p.participant_id}`}
                      className="stage-host-recovery-copybox"
                      readOnly
                      rows={4}
                      value={manualCopy}
                      onFocus={(e) => e.currentTarget.select()}
                    />
                  </div>
                ) : null}
                {reviewOpen ? (
                  <div
                    id={reviewPanelId}
                    className="stage-host-recovery-review"
                  >
                    <p className="stage-host-note">{LATE_PLACEMENT_NOTE}</p>
                    {confirmingReplace ? (
                      <InlineConfirm
                        prompt={`Replace ${name}'s partial audio already on the timeline with the full recording?`}
                        keepLabel="Keep existing audio"
                        actionLabel="Replace audio"
                        disabledReason={rowBusy ? BUSY_REASON : undefined}
                        onKeep={() => setConfirmReplaceId(null)}
                        onConfirm={() => {
                          setConfirmReplaceId(null);
                          onResolveConflict?.(p.participant_id, "replace");
                        }}
                      />
                    ) : (
                      <div className="stage-host-actions">
                        <Button
                          variant="primary"
                          aria-busy={rowBusy || undefined}
                          disabledReason={rowBusy ? BUSY_REASON : undefined}
                          onClick={() =>
                            onResolveConflict?.(p.participant_id, "add")
                          }
                        >
                          Add alongside
                        </Button>
                        <Button
                          variant="danger"
                          disabledReason={rowBusy ? BUSY_REASON : undefined}
                          onClick={() => setConfirmReplaceId(p.participant_id)}
                        >
                          Replace
                        </Button>
                      </div>
                    )}
                  </div>
                ) : null}
              </li>
            );
          })}
          {removed.map(({ gone, lines }) => (
            <li
              key={gone.participant_id}
              className="stage-host-note stage-host-participant"
            >
              <div className="stage-host-participant-head">
                <span>{removedPersonLabel(gone)}</span>
              </div>
              <InboxLines
                lines={lines}
                idFor={(index) =>
                  `${baseId}-inbox-${gone.participant_id}-${index}`
                }
              />
              <PersonLines
                participantId={gone.participant_id}
                name={removedName(gone)}
                busy={busy || recoveryBusyId === gone.participant_id}
                actions={videoActions}
                recorded_until={gone.recorded_until}
                video={gone.video}
                takes={session.takes.length}
              />
              {gone.audio && onStopAddingAudio ? (
                <StopAddingAudio
                  name={removedName(gone)}
                  audio={gone.audio}
                  busy={busy || recoveryBusyId === gone.participant_id}
                  onStop={() =>
                    onStopAddingAudio(gone.participant_id, removedName(gone))
                  }
                />
              ) : null}
            </li>
          ))}
        </ul>
        {session.video_status === "unreadable" ? (
          <p className="stage-host-note">Camera video couldn't be checked.</p>
        ) : null}
        {[...stored, ...removed.map((row) => row.lines)].some(
          (lines) => lines.length > 0,
        ) ? (
          <InboxCheckedLine at={inboxCheckedAt} />
        ) : null}
        {onDismiss ? (
          <div className="stage-host-actions">
            <Button
              variant="link"
              aria-label={`Dismiss video notice from ${heading(session)}`}
              onClick={(event) => {
                const card = event.currentTarget.closest(
                  ".stage-host-record-empty",
                );
                if (card) focusPast(card);
                onDismiss();
              }}
            >
              Dismiss
            </Button>
          </div>
        ) : null}
        {localOnly ? (
          <p
            id={localNoteId}
            className="stage-host-note stage-host-recovery-local"
          >
            {localOnlyNoteOf(tunnel)} Turn on online sharing so guests can send
            their recording from anywhere.{" "}
            <a
              className="stage-host-recovery-guide"
              href={ONLINE_SHARING_GUIDE_URL}
              target="_blank"
              rel="noreferrer"
            >
              How to turn on online sharing{" "}
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          </p>
        ) : null}
      </SessionGroup>
    </div>
  );
}

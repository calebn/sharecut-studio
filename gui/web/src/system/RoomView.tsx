import {
  type CSSProperties,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { useShortLayoutViewport } from "../hooks/useShortLayoutViewport";
import { useFrameAlertList } from "../stage/frame/useFrameAlert";
import { BrandLockup, BrandSymbol, Button } from "../ui";
import type { DrawerDetent } from "../ui/BottomSheet";
import { isUnavailable } from "../ui/disabledReason";
import { Tab, TabList } from "../ui/Tabs";
import { tip } from "../ui/tip";
import { useStableCallback } from "../utils/useStableCallback";
import { DeclinedScrim } from "./DeclinedScrim";
import type { JoinBlocker } from "./joinSheetModel";
import { NotesRail } from "./NotesRail";
import type { NoteDraft, NoteItem } from "./notesRailModel";
import type { StartPromptView } from "./RecordButton";
import { RecordDock } from "./RecordDock";
import { RoomAlert } from "./RoomAlert";
import { RoomFoot } from "./RoomFoot";
import { RoomStatusPill } from "./RoomStatusPill";
import {
  ListenerAvatar,
  ListenerRow,
  RoomTile,
  RoomTileSkeleton,
} from "./RoomTile";
import { RoomTileMenu } from "./RoomTileMenu";
import { roomAlertItems } from "./roomAlertItems";
import type { RoomAlertInput } from "./roomAlertModel";
import { clockText, type RoomPhase } from "./roomPhase";
import {
  type DeviceWork,
  gridColumns,
  isPhoneWidth,
  lookingInLine,
  type RoomPerson,
  type RoomRole,
  roomViewModel,
  type ViewerWidth,
} from "./roomViewModel";
import { Sheet } from "./Sheet";
import { SkeletonBlock } from "./Skeleton";
import { SystemIcon } from "./SystemIcon";
import { useRoomSheetFloor } from "./useRoomSheetFloor";
import {
  type UnreadStore,
  unreadBadgeText,
  useUnreadNotes,
} from "./useUnreadNotes";

const LOADING_TILE_KEYS = ["a", "b", "c", "d"] as const;

/** The phase's identity for the time chip: a new take or state is a new key. */
function phaseKey(phase: RoomPhase): string {
  return phase.kind === "live" ? `live-${phase.take ?? ""}` : phase.kind;
}

export type RoomEndRoom = {
  /** Ending is under way: the button gives way to "Saving the take..." and, when cancellable, Cancel. */
  busy: boolean;
  onEnd: () => void;
  /** Leaves the room open and the take stopped. Only while the end is waiting on the save. */
  onCancel?: () => void;
  disabledReason?: string;
};

export const END_ROOM_LABEL = "End room";
export const END_ROOM_SAVING_LABEL = "Saving the take...";

export type RoomViewProps = {
  seat: RoomRole;
  /** The session title, printed in the header and the one h1 of the page. */
  title: string;
  /** The session's own name, shown first in the embedded header; omitted until known. */
  sessionName?: string;
  people: RoomPerson[];
  lookingIn: number;
  phase: RoomPhase;
  viewerWidth?: ViewerWidth;
  alerts?: RoomAlertInput[];
  /** Whether the Comments rail starts open. The Comments button flips it after that. */
  defaultNotesOpen?: boolean;
  /** On a phone, a live take, or a short screen (30rem tall or less) in any phase, starts the Comments sheet collapsed unless the host opened it. */
  collapseNotesInTake?: boolean;
  /** Owned by the caller so a remount keeps what the host has seen. Phone only; absent counts nothing. */
  unreadStore?: UnreadStore;
  notes: NoteItem[];
  /** The viewer's own participant id, so a guest keeps their own comments. */
  selfId: string;
  /** `false` keeps the draft: the comment could not be sent (say, the take just ended). */
  onSendNote: (note: NoteDraft) => boolean | void;
  unreadNotes?: number;
  onInvite?: () => void;
  /** How many recorded people the room holds; the host sees an Invite tile for each free seat. */
  recordedCap?: number;
  muted?: boolean;
  onStartTake?: () => void;
  onStopTake?: () => void;
  recordBusy?: boolean;
  /** A guest's Done once their take is saved. The view shows it only then. */
  onDone?: () => void;
  device?: DeviceWork;
  onMute?: () => void;
  onComment?: () => void;
  onPause?: () => void;
  /** Stop on the paused dock: a tap, so it asks first (the held Record button already confirmed). */
  onStopPaused?: () => void;
  onMore?: () => void;
  onLeave?: () => void;
  /** The viewer's own tile is pressable and opens the Device sheet. */
  onSelfPress?: () => void;
  /** The host can take another person out of the room; their tile gets a menu. */
  onRemovePerson?: (id: string, name: string) => void;
  /**
   * The viewer said Not now: the room dims behind a peek bar with Join
   * recording (a producer's reads Join to listen), and the rest of the room
   * goes inert.
   */
  declined?: { onJoin: () => void; blocker?: JoinBlocker };
  embedded?: boolean;
  /** Embedded host header only: End room, placed after the status pill and away from Record. */
  endRoom?: RoomEndRoom;
  /** The stage frame shows the alerts in its own slot, so the room draws none. */
  alertsInFrame?: boolean;
  recordDisabledReason?: string;
  startPrompt?: StartPromptView;
  takes?: ReactNode;
  /** Why comments cannot be posted now (no take is open); the composer is disabled with this reason. */
  notesDisabledReason?: string;
  /**
   * Whether the Everyone toggle shows. Defaults on for the host and producers.
   */
  noteVisibility?: boolean;
  /** Room-wide setting: whether guests see other people's live comments. */
  guestsSeeNotes?: boolean;
  /** When set, shows the "Guests see comments" room setting control in the Comments rail. */
  onGuestsSeeNotesChange?: (enabled: boolean) => void;
  guestsSeeNotesBusy?: boolean;
  guestsSeeNotesError?: string | null;
  /** The Session target chip, shown in the header beside the status pill. */
  target?: ReactNode;
  /** A bare page: the room fills 100dvh and clears the top safe area. */
  page?: boolean;
  /** `false` leaves the status pill out: the viewer has no snapshot of the room yet. */
  statusKnown?: boolean;
  /** Placeholder tiles and title, an inert dock, no pill, rail or Comments sheet. */
  loading?: boolean;
  /** Focus the title when this turns true. The title stays focusable by script either way. */
  focusTitle?: boolean;
  /**
   * A sheet the stage draws over the room, resting on its dock. While it is
   * open the Comments sheet stands down; a dock action or scrolling the room
   * away dismisses it.
   */
  stageSheet?: { open: boolean; onDismiss: () => void };
  /**
   * A stage row that shares the Comments bar's row on a phone, where the room
   * has no height for one of its own.
   */
  footer?: ReactNode;
  /** Optional `PODCAST_VIDEO`-gated live video panel mounted inside the room stage. */
  liveVideo?: ReactNode;
};

type RailTab = "comments" | "takes";

function Stage({
  embedded,
  title,
  children,
}: {
  embedded: boolean;
  title: string;
  children: ReactNode;
}) {
  return embedded ? (
    <section className="sys-room-view-stage" aria-label={title}>
      {children}
    </section>
  ) : (
    <main className="sys-room-view-stage">{children}</main>
  );
}

function Dockbar({
  embedded,
  inert,
  children,
}: {
  embedded: boolean;
  inert?: boolean;
  children: ReactNode;
}) {
  return embedded ? (
    <div className="sys-room-view-dock" inert={inert}>
      {children}
    </div>
  ) : (
    <footer className="sys-room-view-dock" inert={inert}>
      {children}
    </footer>
  );
}

/**
 * The one Room surface for every seat. The header, the alert slot, the tile
 * grid with its listener row and the dock form a fixed-height column; the
 * Comments rail sits beside the grid on the desktop. Presentational: the caller
 * owns people, phase and the comments list; the composer's draft is local.
 */
export function RoomView({
  seat,
  title,
  sessionName,
  people,
  lookingIn,
  phase,
  viewerWidth = "desktop",
  alerts,
  defaultNotesOpen,
  collapseNotesInTake = false,
  unreadStore,
  notes,
  selfId,
  onSendNote,
  unreadNotes = 0,
  onInvite,
  recordedCap,
  muted = false,
  onStartTake,
  onStopTake,
  recordBusy = false,
  onDone,
  device,
  onMute,
  onComment,
  onPause,
  onStopPaused,
  onMore,
  onLeave,
  onSelfPress,
  onRemovePerson,
  declined,
  embedded = false,
  endRoom,
  alertsInFrame = false,
  recordDisabledReason,
  startPrompt,
  takes,
  notesDisabledReason,
  noteVisibility,
  guestsSeeNotes,
  onGuestsSeeNotesChange,
  guestsSeeNotesBusy,
  guestsSeeNotesError,
  target,
  page = false,
  statusKnown = true,
  loading = false,
  focusTitle = false,
  liveVideo,
  stageSheet,
  footer,
}: RoomViewProps) {
  const stageSheetOpen = stageSheet?.open ?? false;
  const dismissStageSheet = useStableCallback(() => {
    if (stageSheetOpen) stageSheet?.onDismiss();
  });
  const overSheet = (run: () => void) => () => {
    dismissStageSheet();
    run();
  };
  const titleRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (focusTitle) titleRef.current?.focus();
  }, [focusTitle]);
  const endButtonRef = useRef<HTMLButtonElement>(null);
  const endCancelRef = useRef<HTMLButtonElement>(null);
  const endStatusRef = useRef<HTMLSpanElement>(null);
  const endBusy = endRoom?.busy ?? false;
  const endHasCancel = !!endRoom?.onCancel;
  const endDisabled = isUnavailable(endRoom?.disabledReason);
  // Pressing End room hands focus to the dialog and then to Cancel; a way out of either returns it.
  const endPressed = useRef(false);
  const endCancelFocused = useRef(false);
  useEffect(() => {
    const active = document.activeElement;
    const lost =
      !active ||
      active === document.body ||
      !!active.closest(".sys-room-view-end");
    if (!lost) return;
    if (endBusy) {
      if (endHasCancel && !endCancelFocused.current) {
        endCancelFocused.current = true;
        endCancelRef.current?.focus();
      } else if (!endHasCancel) {
        endStatusRef.current?.focus();
      }
      return;
    }
    endCancelFocused.current = false;
    if (endPressed.current && !endDisabled) {
      endPressed.current = false;
      endButtonRef.current?.focus();
    }
  }, [endBusy, endHasCancel, endDisabled]);
  const tabId = useId();
  const [railTab, setRailTab] = useState<RailTab>("comments");
  const [notesChoice, setNotesChoice] = useState<boolean | undefined>();
  const phone = isPhoneWidth(viewerWidth);
  const short = useShortLayoutViewport();
  const collapsed =
    collapseNotesInTake &&
    phone &&
    (short ||
      phase.kind === "live" ||
      phase.kind === "paused" ||
      phase.kind === "reconnecting");
  const notesOpen = notesChoice ?? (collapsed ? false : defaultNotesOpen);
  const [draft, setDraft] = useState("");
  const defaultEveryone = guestsSeeNotes === true;
  const [everyone, setEveryone] = useState(defaultEveryone);
  const [syncedGuestsSeeNotes, setSyncedGuestsSeeNotes] =
    useState(defaultEveryone);
  if (syncedGuestsSeeNotes !== defaultEveryone) {
    setSyncedGuestsSeeNotes(defaultEveryone);
    setEveryone(defaultEveryone);
  }
  const [detent, setDetent] = useState<DrawerDetent>("half");
  // The chip pins the live clock; clearing it makes the next comment a session comment.
  const [timeCleared, setTimeCleared] = useState<string | null>(null);
  const model = roomViewModel({
    role: seat,
    people,
    phase,
    viewerWidth,
    notesOpen,
    alerts,
    invite: onInvite !== undefined,
    recordedCap,
    canRecord: onStartTake !== undefined && onStopTake !== undefined,
    notes,
    selfId,
    device,
  });
  useFrameAlertList(alertsInFrame ? roomAlertItems(model.alerts) : []);
  const lookingInText = loading ? null : lookingInLine(lookingIn);
  // Under Declined the body is inert and dimmed, so the line is drawn by the
  // Declined layer on top of its bar instead.
  const lookingInNote =
    lookingInText === null || declined ? null : (
      <p className="sys-room-looking-in">
        <SystemIcon name="eye" size={16} />
        {lookingInText}
      </p>
    );
  const pinned =
    phase.kind === "live" || phase.kind === "paused"
      ? clockText(phase.clockSec)
      : null;
  // Clearing holds until the phase changes (a new take, a pause, a save) or the
  // comment is sent, so a cleared chip never comes back on its own mid-take.
  const draftTime = timeCleared === phaseKey(phase) ? null : pinned;
  const paused = phase.kind === "paused";

  const rootRef = useRef<HTMLDivElement>(null);
  const [scrolledAway, setScrolledAway] = useState(false);
  const hostScrolledAway = embedded && scrolledAway;
  useEffect(() => {
    if (!embedded) {
      return;
    }
    const host = rootRef.current?.closest<HTMLElement>(".stage-host");
    if (!host) {
      return;
    }
    const onScroll = () => {
      const away = host.scrollTop > 4;
      setScrolledAway(away);
      if (away) dismissStageSheet();
    };
    host.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      host.removeEventListener("scroll", onScroll);
    };
  }, [embedded, dismissStageSheet]);
  const promptPending = startPrompt?.open === true;
  const commentsSheetOpen =
    model.sheetOpen &&
    !declined &&
    !loading &&
    !hostScrolledAway &&
    !stageSheetOpen;
  const sheetShowing = commentsSheetOpen && !promptPending;
  useRoomSheetFloor(rootRef, commentsSheetOpen || stageSheetOpen, embedded);
  const unread = useUnreadNotes({
    notes,
    selfId,
    loading,
    sheetOpen: model.sheetOpen,
    commentsShowing:
      sheetShowing && (takes === undefined || railTab === "comments"),
    store: phone ? unreadStore : undefined,
  });

  const closeSheet = useCallback(() => setNotesChoice(false), []);
  const showEveryone =
    noteVisibility ?? (seat === "host" || seat === "producer");
  const rail = (
    <NotesRail
      items={notes}
      viewer={seat}
      selfId={selfId}
      draft={draft}
      onDraftChange={setDraft}
      draftTime={draftTime}
      onClearTime={() => setTimeCleared(phaseKey(phase))}
      everyone={everyone}
      onEveryoneChange={showEveryone ? setEveryone : undefined}
      disabledReason={notesDisabledReason}
      guestsSeeNotes={guestsSeeNotes}
      onGuestsSeeNotesChange={onGuestsSeeNotesChange}
      guestsSeeNotesBusy={guestsSeeNotesBusy}
      guestsSeeNotesError={guestsSeeNotesError}
      onSend={(note) => {
        if (onSendNote(note) === false) return;
        setDraft("");
        setTimeCleared(null);
      }}
      paused={paused}
    />
  );
  const railContent =
    takes === undefined ? (
      rail
    ) : (
      <div className="sys-room-view-railtabs">
        <TabList label="Room panels" className="sys-room-view-tabs">
          {(["comments", "takes"] as const).map((id) => (
            <Tab
              key={id}
              id={`${tabId}-${id}`}
              panelId={`${tabId}-panel`}
              selected={railTab === id}
              onClick={() => setRailTab(id)}
            >
              {id === "comments" ? "Comments" : "Takes"}
            </Tab>
          ))}
        </TabList>
        <div
          id={`${tabId}-panel`}
          role="tabpanel"
          aria-labelledby={`${tabId}-${railTab}`}
          className="sys-room-view-tabpanel"
        >
          {railTab === "comments" ? rail : takes}
        </div>
      </div>
    );
  const { dock } = model;
  const panelsLabel = takes === undefined ? "Comments" : "Comments and takes";
  const commentsShowing =
    model.notesOpen && (takes === undefined || railTab === "comments");

  return (
    <div
      ref={rootRef}
      className="sys-room-view"
      data-seat={seat}
      data-width={viewerWidth}
      data-embedded={embedded ? "" : undefined}
      data-declined={declined ? "" : undefined}
      data-page={page ? "" : undefined}
      data-loading={loading ? "" : undefined}
    >
      {embedded ? (
        <div className="sys-room-view-header sys-room-view-header--embedded">
          {sessionName ? (
            <span
              className="sys-room-view-session"
              {...tip({ text: sessionName, drawnOnly: true })}
            >
              {sessionName}
            </span>
          ) : null}
          {target ? <div className="sys-room-view-target">{target}</div> : null}
          <div className="sys-room-view-status">
            <RoomStatusPill phase={phase} />
            {endRoom ? (
              <div
                className="sys-room-view-end"
                data-busy={endRoom.busy ? "" : undefined}
              >
                {endRoom.busy ? (
                  <>
                    <span
                      ref={endStatusRef}
                      tabIndex={-1}
                      className="sys-room-view-end-status"
                      role="status"
                      aria-live="polite"
                    >
                      {END_ROOM_SAVING_LABEL}
                    </span>
                    {endRoom.onCancel ? (
                      <Button
                        ref={endCancelRef}
                        className="sys-room-view-end-cancel"
                        aria-label="Cancel ending the room"
                        onClick={endRoom.onCancel}
                      >
                        Cancel
                      </Button>
                    ) : null}
                  </>
                ) : (
                  <Button
                    ref={endButtonRef}
                    variant="danger"
                    className="sys-room-view-end-button"
                    onClick={() => {
                      endPressed.current = true;
                      endRoom.onEnd();
                    }}
                    disabledReason={endRoom.disabledReason}
                  >
                    {END_ROOM_LABEL}
                  </Button>
                )}
              </div>
            ) : null}
          </div>
        </div>
      ) : (
        <header
          className="sys-room-view-header"
          aria-busy={loading ? true : undefined}
        >
          <BrandSymbol className="sys-room-view-symbol" />
          <BrandLockup name="ShareCut" className="sys-room-view-wordmark" />
          <h1
            className="sys-room-view-title"
            ref={titleRef}
            // Always focusable by script: a title focused in the loading shell
            // stays focused when the room loads, where a browser would drop
            // focus to the page if the title stopped being focusable.
            tabIndex={-1}
          >
            {loading ? (
              <>
                <span className="sr-only">{title}</span>
                <SkeletonBlock className="sys-room-view-title-skeleton" />
              </>
            ) : (
              title
            )}
          </h1>
          {target ? <div className="sys-room-view-target">{target}</div> : null}
          {loading || !statusKnown ? null : <RoomStatusPill phase={phase} />}
        </header>
      )}
      <div className="sys-room-view-body" inert={declined ? true : undefined}>
        <Stage embedded={embedded} title={title}>
          {lookingInNote}
          {alertsInFrame ? null : (
            <div className="sys-room-view-alert">
              <RoomAlert alerts={model.alerts} />
            </div>
          )}
          <div
            className="sys-room-view-grid"
            aria-busy={loading ? true : undefined}
            style={
              {
                "--sys-room-view-columns": loading
                  ? gridColumns(viewerWidth, LOADING_TILE_KEYS.length)
                  : model.columns,
              } as CSSProperties
            }
          >
            {loading && model.alerts.length === 0 ? (
              <p className="sr-only">Joining the room…</p>
            ) : null}
            {loading
              ? LOADING_TILE_KEYS.map((key) => <RoomTileSkeleton key={key} />)
              : model.tiles.map((tile) =>
                  tile.kind === "invite" && onInvite ? (
                    <RoomTile
                      key={tile.key}
                      presence="placeholder"
                      onInvite={onInvite}
                    />
                  ) : tile.kind === "invite" ? null : onRemovePerson &&
                    tile.props.presence !== "placeholder" &&
                    !(tile.props.presence === "live" && tile.props.isMe) ? (
                    <div key={tile.key} className="sys-room-slot">
                      <RoomTile {...tile.props} />
                      <RoomTileMenu
                        id={tile.key}
                        name={tile.props.person.name}
                        onRemove={onRemovePerson}
                      />
                    </div>
                  ) : (
                    <RoomTile
                      key={tile.key}
                      {...(tile.props.presence === "live" && tile.props.isMe
                        ? {
                            ...tile.props,
                            onPress: onSelfPress && overSheet(onSelfPress),
                            you: !embedded,
                          }
                        : tile.props)}
                    />
                  ),
                )}
          </div>
          {!loading && model.listeners.length > 0 ? (
            <ListenerRow>
              {model.listeners.map((listener) => (
                <ListenerAvatar
                  key={listener.key}
                  person={listener.person}
                  label={listener.label}
                />
              ))}
            </ListenerRow>
          ) : null}
          {!loading ? liveVideo : null}
        </Stage>
        {!loading && model.railOpen ? (
          <aside className="sys-room-view-rail" aria-label={panelsLabel}>
            {railContent}
          </aside>
        ) : null}
      </div>
      <RoomFoot footer={footer}>
        {(viewerWidth === "phone" ||
          (viewerWidth === "phone-landscape" && embedded)) &&
        !loading ? (
          <button
            type="button"
            className="sys-room-view-peek"
            inert={declined ? true : undefined}
            aria-haspopup="dialog"
            aria-expanded={sheetShowing}
            onClick={() => {
              dismissStageSheet();
              if (embedded) {
                const host =
                  rootRef.current?.closest<HTMLElement>(".stage-host");
                if (host && host.scrollTop > 0) {
                  host.scrollTo({ top: 0 });
                  setScrolledAway(false);
                }
              }
              if (promptPending) startPrompt.onWait();
              setRailTab("comments");
              setNotesChoice(true);
            }}
          >
            <SystemIcon name="chevron-up" size={16} />
            <span className="sys-room-view-peek-label">Comments</span>
            <span className="sys-room-view-peek-text">
              {model.peek
                ? `${model.peek.author}: ${model.peek.text}`
                : "No comments yet"}
            </span>
            {model.peek?.time && model.peek.take !== undefined ? (
              <>
                {/* As in the rail: one phrase, "Take 2, 0:10", for a screen reader. */}
                <span className="sr-only">{`Take ${model.peek.take}, ${model.peek.time}`}</span>
                <span
                  className="sys-mono sys-room-view-peek-time"
                  aria-hidden="true"
                >
                  {model.peek.time}
                </span>
              </>
            ) : model.peek?.time ? (
              <span className="sys-mono sys-room-view-peek-time">
                {model.peek.time}
              </span>
            ) : null}
            {unread.count > 0 ? (
              <span
                key={unread.pulseKey}
                className="sys-dock-badge sys-dock-badge--inline"
                data-pulse={unread.pulseKey > 0 ? "" : undefined}
              >
                {unreadBadgeText(unread.count)}
                <span className="sr-only"> unread</span>
              </span>
            ) : null}
          </button>
        ) : null}
      </RoomFoot>
      <Dockbar
        embedded={embedded}
        inert={declined || loading ? true : undefined}
      >
        <RecordDock
          seat={model.dockSeat}
          record={
            model.record && onStartTake && onStopTake
              ? {
                  ...model.record,
                  disabledReason:
                    recordDisabledReason ?? model.record.disabledReason,
                  busy: recordBusy,
                  startPrompt,
                  onStart: overSheet(onStartTake),
                  onStop: overSheet(onStopTake),
                  onAskStop: dismissStageSheet,
                  covered: stageSheet?.open === true,
                }
              : undefined
          }
          muted={muted}
          showComment={model.showComment}
          unreadNotes={unreadNotes}
          notes={!model.phoneDock}
          labelled={model.labelledDock}
          notesOpen={commentsShowing}
          dock={dock}
          onDone={onDone}
          onMute={onMute}
          onComment={onComment}
          onPause={onPause}
          onStop={onStopPaused && overSheet(onStopPaused)}
          onNotes={() => {
            dismissStageSheet();
            if (promptPending) {
              startPrompt.onWait();
              setRailTab("comments");
              setNotesChoice(true);
              return;
            }
            if (model.notesOpen && takes !== undefined && railTab === "takes") {
              setRailTab("comments");
              return;
            }
            if (!model.notesOpen) setRailTab("comments");
            setNotesChoice(!model.notesOpen);
          }}
          onMore={onMore && overSheet(onMore)}
          onLeave={onLeave}
        />
      </Dockbar>
      {declined && !loading ? (
        <DeclinedScrim
          phase={phase}
          seat={seat === "producer" ? "producer" : "guest"}
          onJoin={declined.onJoin}
          blocker={declined.blocker}
          lookingIn={lookingInText}
        />
      ) : null}
      {viewerWidth === "desktop" || loading ? null : (
        <Sheet
          form="bottom"
          title={panelsLabel}
          open={commentsSheetOpen}
          panelClassName={
            promptPending
              ? "sys-room-docked sys-room-comments sys-room-comments--yield"
              : "sys-room-docked sys-room-comments"
          }
          onClose={closeSheet}
          detent={detent}
          onDetentChange={setDetent}
        >
          {railContent}
        </Sheet>
      )}
    </div>
  );
}

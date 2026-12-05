import {
  type CSSProperties,
  type MouseEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { useDragInterruptWatch } from "../hooks/useDragInterruptWatch";
import { useLongPress } from "../hooks/useLongPress";
import { presenceColorVar } from "../presence/colors";
import {
  Button,
  Menu,
  MenuSection,
  Pill,
  SegmentedControl,
  ToggleButton,
} from "../ui";
import { useResizeObserver } from "../ui/useResizeObserver";
import { formatPlaybackSpeed } from "../utils/playbackSpeedPref";
import { SKIP_SEC } from "../utils/time";
import { HistoryButtons, type HistoryButtonsProps } from "./HistoryButtons";
import { OverviewStrip, type OverviewTick } from "./OverviewStrip";
import { PlayerChapters } from "./PlayerChapters";
import { SystemIcon } from "./SystemIcon";
import { TimeGoTo } from "./TimeGoTo";
import { barFitKey, useBarFit } from "./useBarFit";
import { VerbButton } from "./VerbButton";

export type PlayerChapter = { title: string; time: string; at: number };

/** What the A/B control plays: the full mix, the edited stems without mix processing, or the original. */
export type HearMode = "mix" | "edited" | "original";

const HEAR_MODES: readonly { id: HearMode; label: string }[] = [
  { id: "mix", label: "Full mix" },
  { id: "edited", label: "Without mix processing" },
  { id: "original", label: "Original" },
];

/** The listening speed: what plays now, the next preset, and why a press does nothing. */
export type PlayerSpeed = {
  /** The chosen speed, a shuttle scan's rate, or a followed leader's rate. */
  rate: number;
  /** The preset a press moves to. */
  next: number;
  /** A shuttle scan above the chosen speed is playing. */
  scan?: boolean;
  /** Why a press does nothing; the button stays focusable and the reason shows beside it. */
  disabledReason?: string;
  onCycle: () => void;
};

export type PlayerProps = {
  form: "bar" | "expanded" | "dock";
  playing: boolean;
  time: string;
  total: string;
  /** Edited-length delta, e.g. `−4:10`. */
  cuts?: string;
  /** The speed button: bar, expanded card and dock. Absent where the form has none (phone bar). */
  speed?: PlayerSpeed;
  /** Mix is re-rendering: a ring on Play and a Status pill. */
  state?: "ready" | "loading" | "mix-updating" | "error";
  /** The short label for a known playback error. */
  errorLabel?: string;
  /**
   * The mix's status ("No mix yet", "Mix out of date") or why Play cannot
   * start ("Import audio to play."), as a visible status line.
   */
  status?: string;
  /** Play cannot start: it is aria-disabled and `status` is its description. */
  playUnavailable?: boolean;
  hearOriginal?: boolean;
  solo?: { label: string; detail: string };
  following?: {
    name: string;
    colorIndex: number;
    /** Why the follow is partial (host-only tab, audition mode); tooltip and screen-reader text. */
    detail?: string;
  };
  /** Drops A/B and the mix pills (Guest Review). */
  guest?: boolean;
  title?: string;
  chapters?: readonly PlayerChapter[];
  chapter?: number;
  peaks?: readonly number[];
  ticks?: readonly OverviewTick[];
  playhead?: number;
  /** Episode length in seconds, for the total readout and overview slider. */
  duration?: number;
  /** Seeks to a 0 to 1 fraction of the episode from the expanded overview strip. */
  onSeek?: (fraction: number) => void;
  onScrub?: (phase: "start" | "cancel") => void;
  onPlayPause: () => void;
  onSkip?: (seconds: number) => void;
  /**
   * A press on A hears the original at once. Released quickly it stays on
   * (latched); held past `HOLD_MS` it returns to what was playing on release.
   */
  onHearOriginal?: (on: boolean) => void;
  /**
   * The hear menu, opened by a right-click, a long press or its chevron. Omit
   * it for a guest, who hears the mix only.
   */
  hearMenu?: {
    mode: HearMode;
    editMode?: Exclude<HearMode, "original">;
    onMode: (mode: HearMode) => void;
  };
  onComment?: () => void;
  /** Phone Editor history actions. Both travel with the Player. */
  history?: HistoryButtonsProps;
  /** Dock only: opens the Chapters sheet. Absent when there are no chapters. */
  onChapters?: () => void;
  /** Dock only: explains the status where its text has no room (a folded frame). */
  onStatusInfo?: () => void;
  onExpand?: () => void;
  expandChevron?: boolean;
  onSeekTo?: (sec: number) => void;
  onCollapse?: () => void;
  /** Audio error: tries again. Shown in the bar and in the expanded form. */
  onRetry?: () => void;
  /** A chapter row was chosen. The host seeks (#2292). */
  onChapter?: (index: number) => void;
  /** The "×" on the Following pill. */
  onUnfollow?: () => void;
  onClearSolo?: () => void;
};

function Skip({
  seconds,
  onSkip,
}: {
  seconds: number;
  onSkip?: (seconds: number) => void;
}) {
  const back = seconds < 0;
  const label = `${back ? "Back" : "Forward"} ${SKIP_SEC} seconds`;
  return (
    <button
      type="button"
      className="sys-icon-btn sys-player-skip"
      aria-label={label}
      title={label}
      onClick={() => onSkip?.(seconds)}
    >
      <SystemIcon name={back ? "skip-back-15" : "skip-forward-15"} size={24} />
    </button>
  );
}

function Play({
  playing,
  state,
  following,
  playUnavailable,
  statusId,
  soloId,
  solo,
  guest,
  onPlayPause,
}: PlayerProps & { statusId: string; soloId: string }) {
  const describedBy =
    [playUnavailable ? statusId : "", solo && !guest ? soloId : ""]
      .filter(Boolean)
      .join(" ") || undefined;
  const style = following
    ? ({
        "--sys-follow": presenceColorVar(following.colorIndex),
      } as CSSProperties)
    : undefined;
  return (
    <span
      className="sys-play"
      style={style}
      data-following={following ? "" : undefined}
    >
      <VerbButton
        verb="play"
        alt={playing}
        label={playing ? "Pause" : "Play"}
        className="sys-play-btn"
        size={20}
        onClick={onPlayPause}
        aria-busy={state === "loading" ? true : undefined}
        aria-disabled={playUnavailable || undefined}
        aria-describedby={describedBy}
      />
      {following ? (
        <SystemIcon
          name="locate-fixed"
          size={12}
          className="sys-player-follow-mark"
        />
      ) : null}
      {state === "loading" ? (
        <SystemIcon
          name="progress-ring"
          size={48}
          progress={0.3}
          className="sys-play-ring"
        />
      ) : null}
    </span>
  );
}

/** Back 15 s, Play and forward 15 s: the same trio in the bar and the expanded form. */
function PlayCluster(
  props: PlayerProps & { statusId: string; soloId: string },
) {
  return (
    <>
      <Skip seconds={-SKIP_SEC} onSkip={props.onSkip} />
      <Play {...props} />
      <Skip seconds={SKIP_SEC} onSkip={props.onSkip} />
    </>
  );
}

/** The cuts delta: the edited length changes, so it stays beside the time. */
function CutsPill({ cuts }: Pick<PlayerProps, "cuts">) {
  return cuts ? (
    <Pill className="sys-player-cuts" title="Length change from your cuts">
      <span className="sys-mono">{cuts}</span>
    </Pill>
  ) : null;
}

/** One button that steps 1×, 1.25×, 1.5×, 2×; a scan shows its own rate. The change is spoken by the store, not by this name. */
function SpeedButton({
  speed,
  reasonId,
}: {
  speed: PlayerProps["speed"];
  reasonId: string;
}) {
  if (!speed) return null;
  const now = formatPlaybackSpeed(speed.rate);
  const blocked = speed.disabledReason !== undefined;
  return (
    <button
      type="button"
      className="sys-player-speed"
      aria-label={`Playback speed, ${now}`}
      aria-disabled={blocked || undefined}
      aria-describedby={blocked ? reasonId : undefined}
      title={
        blocked
          ? speed.disabledReason
          : `Playback speed ${now}. Next: ${formatPlaybackSpeed(speed.next)}`
      }
      data-scan={speed.scan ? "" : undefined}
      onClick={speed.onCycle}
    >
      {now}
    </button>
  );
}

/** Why the speed button does nothing, in text beside it. */
function SpeedReason({
  speed,
  id,
}: {
  speed: PlayerProps["speed"];
  id: string;
}) {
  return speed?.disabledReason ? (
    <span id={id} className="sys-player-speed-reason">
      {speed.disabledReason}
    </span>
  ) : null;
}

/** The status line: the mix's state or why Play cannot start. Names Play's description. */
function StatusLine({
  status,
  id,
}: Pick<PlayerProps, "status"> & { id: string }) {
  return status ? (
    <span id={id} className="sys-player-status">
      <Pill className="sys-player-pill" title={status}>
        <SystemIcon name="triangle-alert" size={12} />
        <span className="sys-player-pill-text">{status}</span>
      </Pill>
    </span>
  ) : null;
}

/**
 * Following, solo, mix and error Status pills. On a narrow Player the text
 * hides and the glyph stays; the text is still read.
 */
function StatePills({
  soloId,
  solo,
  state,
  errorLabel = "Audio error",
  guest,
  following,
  onUnfollow,
  onClearSolo,
  onRetry,
}: PlayerProps & { soloId: string }) {
  const clearSolo = (event: MouseEvent<HTMLButtonElement>) => {
    const button = event.currentTarget;
    const host = button.closest(".sys-player-host, .sys-player--expanded");
    onClearSolo?.();
    host
      ?.querySelector<HTMLElement>(".sys-play-btn")
      ?.focus({ preventScroll: true });
  };
  const followingLabel = following ? `Following ${following.name}` : "";
  return (
    <>
      <span className="sr-only" aria-live="polite" data-follow-detail>
        {following?.detail ?? followingLabel}
      </span>
      {following ? (
        <Pill
          className="sys-player-pill sys-player-following"
          title={
            following.detail
              ? `${followingLabel} · ${following.detail}`
              : followingLabel
          }
        >
          <SystemIcon name="locate-fixed" size={12} />
          <span className="sys-player-pill-text">{followingLabel}</span>
          {following.detail ? (
            <span className="sys-player-pill-detail" aria-hidden>
              · {following.detail}
            </span>
          ) : null}
          {following.detail && onUnfollow ? (
            <button
              type="button"
              className="sys-pill-x"
              aria-label={`Stop following ${following.name}`}
              title="Stop following"
              onClick={onUnfollow}
            >
              <SystemIcon name="x" size={12} />
            </button>
          ) : null}
        </Pill>
      ) : null}
      {solo && !guest ? (
        <span id={soloId} hidden>
          {solo.detail}
        </span>
      ) : null}
      {solo && !guest ? (
        <Pill className="sys-player-pill sys-player-solo" title={solo.detail}>
          <SystemIcon name="headphones" size={12} />
          <span className="sys-player-pill-text">Solo {solo.label}</span>
          {onClearSolo ? (
            <button
              type="button"
              className="sys-pill-x"
              aria-label="Clear solo"
              title="Clear solo"
              onClick={clearSolo}
            >
              <SystemIcon name="x" size={12} />
            </button>
          ) : null}
        </Pill>
      ) : null}
      {state === "mix-updating" ? (
        <Pill className="sys-player-pill sys-player-mix" title="Updating mix">
          <SystemIcon name="progress-ring" size={12} progress={0.3} />
          <span className="sys-player-pill-text">Updating mix</span>
        </Pill>
      ) : null}
      {state === "error" ? (
        <>
          <Pill className="sys-player-pill sys-pill--danger" title={errorLabel}>
            <SystemIcon name="octagon-alert" size={12} />
            <span className="sys-player-pill-text">{errorLabel}</span>
          </Pill>
          <Button variant="link" className="sys-player-retry" onClick={onRetry}>
            Retry
          </Button>
        </>
      ) : null}
    </>
  );
}

/** A press on A longer than this is a hold: letting go goes back to what was playing. */
const HOLD_MS = 250;

/** Hold-to-hear on A: down hears the original, a quick release latches it, a held release restores. */
function useHoldToHear(
  original: boolean,
  onHearOriginal: PlayerProps["onHearOriginal"],
) {
  const press = useRef<{ at: number; was: boolean } | null>(null);
  const swallowClick = useRef(false);
  const watch = useDragInterruptWatch();
  // A blur, pagehide, hidden tab or rotation ends the hold like a lift: put B
  // back if the hold started from B and keep the finger's click from latching A.
  const interrupt = () => {
    watch.stop();
    const current = press.current;
    press.current = null;
    if (!current) return;
    swallowClick.current = true;
    if (!current.was) onHearOriginal?.(false);
  };
  const release = (cancelled: boolean) => {
    watch.stop();
    const current = press.current;
    press.current = null;
    if (!current) return;
    const held = performance.now() - current.at >= HOLD_MS;
    if (!current.was && (held || cancelled)) {
      swallowClick.current = held;
      onHearOriginal?.(false);
    }
  };
  return {
    onPointerDown: (event: ReactPointerEvent<HTMLButtonElement>) => {
      if (event.button !== 0) return;
      swallowClick.current = false;
      press.current = { at: performance.now(), was: original };
      watch.start(interrupt);
      event.currentTarget.setPointerCapture?.(event.pointerId);
      if (!original) onHearOriginal?.(true);
    },
    onPointerUp: () => release(false),
    onPointerCancel: () => release(true),
    // A keyboard click has no pointer press, so a flag left by a lift that
    // happened while the page was away must not eat it.
    onKeyDown: () => {
      swallowClick.current = false;
    },
    onClick: () => {
      if (swallowClick.current) {
        swallowClick.current = false;
        return;
      }
      onHearOriginal?.(true);
    },
  };
}

/**
 * The A/B audition control (design system 21): A is the original, B the edit.
 * Right-click or long-press it, or use the chevron, for the hear menu.
 */
function HearOriginal({
  hearOriginal,
  onHearOriginal,
  hearMenu,
}: Pick<PlayerProps, "hearOriginal" | "onHearOriginal" | "hearMenu">) {
  const original = hearOriginal ?? false;
  const [open, setOpen] = useState(false);
  const hold = useHoldToHear(original, onHearOriginal);
  // A held A is the hold gesture, so a long press there never opens the menu.
  const longPress = useLongPress((target) => {
    if (target instanceof Element && target.closest(".sys-player-a")) return;
    setOpen(true);
  });
  const bMode =
    hearMenu?.editMode ??
    (hearMenu && hearMenu.mode !== "original" ? hearMenu.mode : undefined);
  const bModeLabel = bMode
    ? HEAR_MODES.find((entry) => entry.id === bMode)?.label
    : undefined;
  const bTitle = bModeLabel
    ? `Hear the edit — ${bModeLabel} (B)`
    : "Hear the edit (B)";
  const group = (
    <SegmentedControl label="Audition" className="sys-player-ab">
      <ToggleButton
        quiet
        className="sys-player-a"
        pressed={original}
        title="Hear the original (A)"
        aria-keyshortcuts="A"
        {...hold}
      >
        A
      </ToggleButton>
      <ToggleButton
        quiet
        pressed={!original}
        title={bTitle}
        aria-keyshortcuts="B"
        onClick={() => onHearOriginal?.(false)}
      >
        B
      </ToggleButton>
    </SegmentedControl>
  );
  if (!hearMenu) return group;
  return (
    <span
      className="sys-player-hear"
      onContextMenu={(event) => {
        event.preventDefault();
        setOpen(true);
      }}
      {...longPress}
    >
      {group}
      <Menu
        open={open}
        onOpenChange={setOpen}
        label="Hear"
        className="ui-menu-root sys-menu sys-player-hear-menu"
        trigger={(props) => (
          <button
            type="button"
            className="sys-icon-btn sys-player-hear-more"
            aria-label="Hear options"
            title="Hear options"
            {...props}
          >
            <SystemIcon name="chevron-down" size={16} />
          </button>
        )}
      >
        <MenuSection label="Hear">
          <SegmentedControl role="none" className="sys-player-hear-modes">
            {HEAR_MODES.map((entry) => (
              <ToggleButton
                key={entry.id}
                quiet
                role="menuitemradio"
                tabIndex={-1}
                pressed={hearMenu.mode === entry.id}
                aria-checked={hearMenu.mode === entry.id}
                onClick={() => {
                  setOpen(false);
                  hearMenu.onMode(entry.id);
                }}
              >
                {entry.label}
              </ToggleButton>
            ))}
          </SegmentedControl>
        </MenuSection>
      </Menu>
    </span>
  );
}

const DOCK_RESERVE = "--player-dock-height";

/** At large text the dock outgrows its token, so the sheets and toast rest on its measured height. */
function useDockReserve(
  dock: RefObject<HTMLElement | null>,
  transport: RefObject<HTMLElement | null>,
) {
  useResizeObserver([dock, transport], () => {
    const el = dock.current;
    if (!el) return;
    const root = document.documentElement;
    root.style.removeProperty(DOCK_RESERVE);
    const token = Number.parseFloat(getComputedStyle(el).minBlockSize) || 0;
    const height = el.getBoundingClientRect().height;
    if (token > 0 && height > token + 0.5)
      root.style.setProperty(DOCK_RESERVE, `${height}px`);
  });
  useLayoutEffect(
    () => () => {
      document.documentElement.style.removeProperty(DOCK_RESERVE);
    },
    [],
  );
}

/**
 * The phone guest's Listen dock: the scrubber, the readout, and the transport
 * with a labelled Comment button. It never expands, so nothing is hidden a
 * tap away. The status reads as text here, not a clipped glyph.
 */
function Dock(
  props: PlayerProps & { statusId: string; speedReasonId: string },
) {
  const {
    time,
    total,
    duration,
    state,
    status,
    chapters = [],
    chapter,
  } = props;
  const centre = status ?? chapters[chapter ?? -1]?.title;
  const dockRef = useRef<HTMLDivElement>(null);
  const transportRef = useRef<HTMLDivElement>(null);
  useDockReserve(dockRef, transportRef);
  return (
    <div
      role="region"
      aria-label="Player"
      className="sys-player-host"
      data-state={state}
    >
      <div ref={dockRef} className="sys-listen-dock">
        <div className="sys-listen-dock-strip">
          <OverviewStrip
            height={32}
            peaks={props.peaks}
            ticks={props.ticks}
            playhead={props.playhead}
            duration={props.duration}
            onSeek={props.onSeek}
            onScrub={props.onScrub}
            label="Episode overview"
          />
        </div>
        <span className="sys-listen-dock-elapsed sys-player-now">{time}</span>
        <div className="sys-listen-dock-centre">
          {status ? (
            <>
              <span id={props.statusId} className="sys-listen-dock-status">
                <SystemIcon name="triangle-alert" size={12} />
                <span className="sys-listen-dock-status-text">{status}</span>
              </span>
              {props.onStatusInfo ? (
                <button
                  type="button"
                  className="sys-icon-btn sys-listen-dock-status-btn"
                  aria-label={status}
                  title={status}
                  onClick={props.onStatusInfo}
                >
                  <SystemIcon name="triangle-alert" size={16} />
                </button>
              ) : null}
            </>
          ) : centre ? (
            <span className="sys-listen-dock-chapter">{centre}</span>
          ) : null}
          <SpeedReason speed={props.speed} id={props.speedReasonId} />
          <StatePills {...props} soloId={props.statusId} />
        </div>
        {duration === undefined || duration > 0 ? (
          <span className="sys-listen-dock-total sys-player-total">
            {total}
          </span>
        ) : null}
        <div ref={transportRef} className="sys-listen-dock-transport">
          {props.onChapters ? (
            <button
              type="button"
              className="sys-icon-btn sys-listen-dock-chapters"
              aria-label="Chapters"
              title="Chapters"
              onClick={props.onChapters}
            >
              <SystemIcon name="list" size={20} />
            </button>
          ) : null}
          <div className="sys-listen-dock-cluster">
            <PlayCluster {...props} soloId={props.statusId} />
          </div>
          <SpeedButton speed={props.speed} reasonId={props.speedReasonId} />
          {props.onComment ? (
            <button
              type="button"
              className="sys-listen-dock-comment"
              aria-label={`Comment at ${time}`}
              title={`Comment at ${time}`}
              onClick={props.onComment}
            >
              <SystemIcon name="message-square" size={16} />
              <span className="sys-listen-dock-comment-label">Comment</span>
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}

/** The Player in its 56 px bar form and its expanded form. Props only. */
export function Player(props: PlayerProps) {
  const headingId = useId();
  const statusId = useId();
  const speedReasonId = useId();
  const soloId = useId();
  const barToggleRef = useRef<HTMLButtonElement>(null);
  const expandRef = useRef<HTMLButtonElement>(null);
  const barHostRef = useRef<HTMLDivElement>(null);
  const [timeOpen, setTimeOpen] = useState(false);
  const collapseRef = useRef<HTMLButtonElement>(null);
  const lastForm = useRef(props.form);
  const {
    form,
    time,
    total,
    duration,
    state,
    guest,
    title,
    chapters = [],
    chapter,
    peaks,
    ticks,
    playhead,
    onComment,
    onExpand,
    expandChevron,
    onSeekTo,
    onCollapse,
    onChapter,
  } = props;
  // Expanding or collapsing swaps the control that was focused for its twin;
  // when focus was lost with it, put it on the toggle for the new state.
  useEffect(() => {
    if (lastForm.current === form) return;
    lastForm.current = form;
    const active = document.activeElement;
    if (active && active !== document.body) return;
    const chevron = expandRef.current;
    const barTarget =
      chevron && chevron.getClientRects().length > 0 ? chevron : null;
    (form === "bar"
      ? (barTarget ?? barToggleRef.current)
      : collapseRef.current
    )?.focus({ preventScroll: true });
  }, [form]);
  useBarFit(barHostRef, form === "bar", barFitKey({ ...props, timeOpen }));
  if (form === "dock")
    return (
      <Dock {...props} statusId={statusId} speedReasonId={speedReasonId} />
    );
  if (form === "bar") {
    const hasTotal = onSeekTo
      ? (duration ?? 0) > 0
      : duration === undefined || duration > 0;
    const clock = hasTotal ? `${time} / ${total}` : time;
    const errorLabel =
      state === "error" ? (props.errorLabel ?? "Audio error") : undefined;
    const expandLabel = errorLabel
      ? `${errorLabel}. Expand player`
      : "Expand player";
    const errorMark = errorLabel ? (
      <SystemIcon
        name="octagon-alert"
        size={16}
        className="sys-player-error-mark"
      />
    ) : null;
    const sideStatus = (
      <>
        <StatusLine status={props.status} id={statusId} />
        <StatePills {...props} soloId={soloId} />
      </>
    );
    return (
      <div
        role="group"
        aria-label="Player"
        className="sys-player-host"
        data-history={props.history ? "" : undefined}
        data-state={state}
        ref={barHostRef}
      >
        <div className="sys-player">
          <div className="sys-player-left">
            {onSeekTo && (!onExpand || expandChevron) ? (
              <TimeGoTo
                time={time}
                total={total}
                duration={duration}
                onSeekTo={onSeekTo}
                unavailable={props.playUnavailable}
                describedBy={statusId}
                buttonRef={barToggleRef}
                onOpenChange={setTimeOpen}
              />
            ) : (
              <button
                ref={barToggleRef}
                type="button"
                className="sys-player-time"
                data-player-expand={onExpand ? "" : undefined}
                aria-label={`${clock}. ${expandLabel}`}
                onClick={onExpand}
              >
                <span className="sys-player-now">{time}</span>
                {hasTotal ? (
                  <span className="sys-player-total">{` / ${total}`}</span>
                ) : null}
                {errorMark}
              </button>
            )}
            {expandChevron && onExpand ? (
              <button
                ref={expandRef}
                type="button"
                className="sys-icon-btn sys-player-expand"
                aria-label={expandLabel}
                title={expandLabel}
                onClick={onExpand}
              >
                <SystemIcon name="chevron-up" size={16} />
                {errorMark}
              </button>
            ) : null}
            <CutsPill cuts={props.cuts} />
            <SpeedButton speed={props.speed} reasonId={speedReasonId} />
            <SpeedReason speed={props.speed} id={speedReasonId} />
          </div>
          <div className="sys-player-center">
            <PlayCluster {...props} statusId={statusId} soloId={soloId} />
          </div>
          <div className="sys-player-right">
            {guest ? null : (
              <HearOriginal
                hearOriginal={props.hearOriginal}
                onHearOriginal={props.onHearOriginal}
                hearMenu={props.hearMenu}
              />
            )}
            {props.history ? sideStatus : null}
            {props.history ? (
              <HistoryButtons {...props.history} placement="player" />
            ) : null}
            {onComment ? (
              <VerbButton
                verb="comment"
                className={`sys-player-comment${guest ? " sys-player-comment--guest" : ""}`}
                onClick={onComment}
              />
            ) : null}
            {props.history ? null : sideStatus}
          </div>
        </div>
      </div>
    );
  }
  return (
    <section
      aria-labelledby={headingId}
      className="sys-player sys-player--expanded"
    >
      <div className="sys-player-head">
        <div>
          <h2 id={headingId} className="sys-player-title">
            {title}
          </h2>
          {chapter !== undefined && chapters[chapter] ? (
            <p className="sys-player-chapter">{chapters[chapter].title}</p>
          ) : null}
        </div>
        {onCollapse ? (
          <button
            ref={collapseRef}
            type="button"
            className="sys-icon-btn"
            aria-label="Collapse player"
            title="Collapse player"
            onClick={onCollapse}
          >
            <SystemIcon name="chevron-down" size={16} />
          </button>
        ) : null}
      </div>
      <OverviewStrip
        height={64}
        peaks={peaks}
        ticks={ticks}
        playhead={playhead}
        duration={props.duration}
        onSeek={props.onSeek}
        onScrub={props.onScrub}
        label="Episode overview"
      />
      <p className="sys-player-readout">
        {onSeekTo ? (
          <TimeGoTo
            time={time}
            total={(props.duration ?? 0) > 0 ? total : undefined}
            duration={duration}
            onSeekTo={onSeekTo}
            unavailable={props.playUnavailable}
            describedBy={statusId}
          />
        ) : (
          <>
            <span className="sys-player-now">{time}</span>
            {(props.duration ?? 0) > 0 ? (
              <span className="sys-player-total">{` / ${total}`}</span>
            ) : null}
          </>
        )}
        <CutsPill cuts={props.cuts} />
        <SpeedReason speed={props.speed} id={speedReasonId} />
        <StatusLine status={props.status} id={statusId} />
        <StatePills {...props} soloId={soloId} />
      </p>
      <div className="sys-player-center sys-player-center--large">
        <PlayCluster {...props} statusId={statusId} soloId={soloId} />
      </div>
      <div className="sys-player-actions">
        <SpeedButton speed={props.speed} reasonId={speedReasonId} />
        {guest ? null : (
          <HearOriginal
            hearOriginal={props.hearOriginal}
            onHearOriginal={props.onHearOriginal}
            hearMenu={props.hearMenu}
          />
        )}
        {props.history ? (
          <HistoryButtons {...props.history} placement="player" />
        ) : null}
        {onComment ? (
          <VerbButton
            verb="comment"
            className="sys-player-expanded-comment"
            showLabel
            onClick={onComment}
          />
        ) : null}
      </div>
      <PlayerChapters
        chapters={chapters}
        current={chapter}
        onChapter={onChapter}
      />
    </section>
  );
}

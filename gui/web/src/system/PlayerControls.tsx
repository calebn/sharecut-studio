import {
  type CSSProperties,
  type KeyboardEventHandler,
  memo,
  type RefObject,
  useLayoutEffect,
  useRef,
} from "react";
import { ariaKeyShortcutsFor } from "../keymap/registry";
import { presenceColorVar } from "../presence/colors";
import { Pill } from "../ui";
import { unavailableReason } from "../ui/disabledReason";
import { tip } from "../ui/tip";
import { useResizeObserver } from "../ui/useResizeObserver";
import { formatPlaybackSpeed } from "../utils/playbackSpeedPref";
import { formatTimeShort, SKIP_SEC } from "../utils/time";
import { DockComment } from "./DockComment";
import type { HistoryButtonsProps } from "./HistoryButtons";
import {
  OverviewStrip,
  type OverviewStripProps,
  type OverviewTick,
} from "./OverviewStrip";
import { type MixActionProp, PlayerStatePills } from "./PlayerStatePills";
import { SystemIcon } from "./SystemIcon";
import { VerbButton } from "./VerbButton";

export type PlayerChapter = { title: string; time: string; at: number };

/** What the A/B control plays: the full mix, the edited stems without mix processing, or the original. */
export type HearMode = "mix" | "edited" | "original";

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
  status?: string;
  /** Play cannot start: it is aria-disabled and `status` is its description. */
  playUnavailable?: boolean;
  hearOriginal?: boolean;
  solo?: { label: string; detail: string };
  following?: {
    name: string;
    srName?: string;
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
  abKeys?: { a?: string; b?: string };
  onKeyDown?: KeyboardEventHandler<HTMLElement>;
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
  /** The project has not loaded: Comment is aria-disabled and `status` is its description. */
  commentUnavailable?: boolean;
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
  /** Optional live playhead hook so clock/overview leaves update at 60 Hz without re-rendering Player. */
  useLivePlayhead?: () => number;
} & MixActionProp;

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
      onClick={() => onSkip?.(seconds)}
      {...tip(label)}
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
        aria-keyshortcuts={ariaKeyShortcutsFor("transport.togglePlay")}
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
export function PlayCluster(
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
export function CutsPill({ cuts }: Pick<PlayerProps, "cuts">) {
  return cuts ? (
    <Pill className="sys-player-cuts" tip="Length change from your cuts">
      <span className="sys-mono">{cuts}</span>
    </Pill>
  ) : null;
}

/** One button that steps 1×, 1.25×, 1.5×, 2×; a scan shows its own rate. The change is spoken by the store, not by this name. */
export function SpeedButton({
  speed,
  reasonId,
}: {
  speed: PlayerProps["speed"];
  reasonId: string;
}) {
  if (!speed) return null;
  const now = formatPlaybackSpeed(speed.rate);
  const reason = unavailableReason(speed.disabledReason);
  const blocked = reason !== undefined;
  return (
    <button
      type="button"
      className="sys-player-speed"
      aria-label={`Playback speed, ${now}`}
      aria-disabled={blocked || undefined}
      data-scan={speed.scan ? "" : undefined}
      onClick={speed.onCycle}
      {...tip(
        reason ??
          `Playback speed ${now}. Next: ${formatPlaybackSpeed(speed.next)}`,
        { "aria-describedby": blocked ? reasonId : undefined },
      )}
    >
      {now}
    </button>
  );
}

/** Why the speed button does nothing, in text beside it. */
export function SpeedReason({
  speed,
  id,
}: {
  speed: PlayerProps["speed"];
  id: string;
}) {
  const reason = unavailableReason(speed?.disabledReason);
  return reason !== undefined ? (
    <span id={id} className="sys-player-speed-reason">
      {reason}
    </span>
  ) : null;
}

/** The status line: the mix's state or why Play cannot start. Names Play's description. */
export function StatusLine({
  status,
  id,
}: Pick<PlayerProps, "status"> & { id: string }) {
  return status ? (
    <span id={id} className="sys-player-status">
      <Pill className="sys-player-pill" tip={{ text: status, drawnOnly: true }}>
        <SystemIcon name="triangle-alert" size={12} />
        <span className="sys-player-pill-text">{status}</span>
      </Pill>
    </span>
  ) : null;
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

/** Overview strip leaf subscribing to the live playhead without re-rendering the Player. */
export const LiveOverviewStrip = memo(function LiveOverviewStrip({
  useLivePlayhead,
  duration = 0,
  ...rest
}: Omit<OverviewStripProps, "playhead"> & {
  useLivePlayhead: () => number;
}) {
  const playheadSec = useLivePlayhead();
  return (
    <OverviewStrip
      {...rest}
      duration={duration}
      playhead={duration > 0 ? playheadSec / duration : 0}
    />
  );
});

const LiveDockElapsed = memo(function LiveDockElapsed({
  useLivePlayhead,
}: {
  useLivePlayhead: () => number;
}) {
  const playheadSec = useLivePlayhead();
  return (
    <span className="sys-listen-dock-elapsed sys-player-now">
      {formatTimeShort(playheadSec)}
    </span>
  );
});

const LiveDockComment = memo(function LiveDockComment({
  useLivePlayhead,
  unavailable,
  statusId,
  onComment,
}: {
  useLivePlayhead: () => number;
  unavailable?: boolean;
  statusId?: string;
  onComment: () => void;
}) {
  const playheadSec = useLivePlayhead();
  return (
    <DockComment
      time={formatTimeShort(playheadSec)}
      unavailable={unavailable}
      statusId={statusId}
      onComment={onComment}
    />
  );
});

/**
 * The phone guest's Listen dock: the scrubber, the readout, and the transport
 * with a labelled Comment button. It never expands, so nothing is hidden a
 * tap away. The status reads as text here, not a clipped glyph.
 */
export const Dock = memo(function Dock(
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
    useLivePlayhead,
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
          {useLivePlayhead ? (
            <LiveOverviewStrip
              height={32}
              useLivePlayhead={useLivePlayhead}
              peaks={props.peaks}
              ticks={props.ticks}
              duration={props.duration}
              onSeek={props.onSeek}
              onScrub={props.onScrub}
              label="Episode overview"
            />
          ) : (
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
          )}
        </div>
        {useLivePlayhead ? (
          <LiveDockElapsed useLivePlayhead={useLivePlayhead} />
        ) : (
          <span className="sys-listen-dock-elapsed sys-player-now">{time}</span>
        )}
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
                  onClick={props.onStatusInfo}
                  {...tip(status)}
                >
                  <SystemIcon name="triangle-alert" size={16} />
                </button>
              ) : null}
            </>
          ) : centre ? (
            <span className="sys-listen-dock-chapter">{centre}</span>
          ) : null}
          <SpeedReason speed={props.speed} id={props.speedReasonId} />
          <PlayerStatePills {...props} soloId={props.statusId} />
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
              onClick={props.onChapters}
              {...tip("Chapters")}
            >
              <SystemIcon name="list" size={20} />
            </button>
          ) : null}
          <div className="sys-listen-dock-cluster">
            <PlayCluster {...props} soloId={props.statusId} />
          </div>
          <SpeedButton speed={props.speed} reasonId={props.speedReasonId} />
          {props.onComment ? (
            useLivePlayhead ? (
              <LiveDockComment
                useLivePlayhead={useLivePlayhead}
                unavailable={props.commentUnavailable}
                statusId={status ? props.statusId : undefined}
                onComment={props.onComment}
              />
            ) : (
              <DockComment
                time={time}
                unavailable={props.commentUnavailable}
                statusId={status ? props.statusId : undefined}
                onComment={props.onComment}
              />
            )
          ) : null}
        </div>
      </div>
    </div>
  );
});

import {
  memo,
  type ReactNode,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { useDragInterruptWatch } from "../hooks/useDragInterruptWatch";
import { useLongPress } from "../hooks/useLongPress";
import { titleWithAriaKey as withKey } from "../keymap/shortcutDisplay";
import { Menu, MenuSection, SegmentedControl, ToggleButton } from "../ui";
import { tip } from "../ui/tip";
import { transportTimecode } from "../utils/time";
import { HistoryButtons } from "./HistoryButtons";
import { HEAR_MODES } from "./hearModes";
import { OverviewStrip } from "./OverviewStrip";
import { PlayerChapters } from "./PlayerChapters";
import {
  CutsPill,
  Dock,
  LiveOverviewStrip,
  PlayCluster,
  type PlayerProps,
  SpeedButton,
  SpeedReason,
  StatusLine,
} from "./PlayerControls";
import { PlayerStatePills } from "./PlayerStatePills";
import { SystemIcon } from "./SystemIcon";
import { TimeGoTo } from "./TimeGoTo";
import { barFitKey, useBarFit } from "./useBarFit";
import { VerbButton } from "./VerbButton";

export type {
  HearMode,
  PlayerChapter,
  PlayerProps,
  PlayerSpeed,
} from "./PlayerControls";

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

function AbLabel({ word, letter }: { word: string; letter: string }) {
  return (
    <>
      <span className="sys-player-ab-letter">{letter}</span>{" "}
      <span className="sys-player-ab-word">{word}</span>
    </>
  );
}

/**
 * The A/B audition control (design system 21): A is the original, B the edit.
 * Right-click or long-press it, or use the chevron, for the hear menu.
 */
function HearOriginal({
  hearOriginal,
  onHearOriginal,
  hearMenu,
  abKeys,
}: Pick<
  PlayerProps,
  "hearOriginal" | "onHearOriginal" | "hearMenu" | "abKeys"
>) {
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
  const bTitle = withKey(
    bModeLabel ? `Hear the edit — ${bModeLabel}` : "Hear the edit",
    abKeys?.b,
  );
  const group = (
    <SegmentedControl label="Audition" className="sys-player-ab">
      <ToggleButton
        quiet
        className="sys-player-a"
        pressed={original}
        tip={withKey("Hear the original", abKeys?.a)}
        aria-keyshortcuts={abKeys?.a}
        {...hold}
      >
        <AbLabel word="Original" letter="A" />
      </ToggleButton>
      <ToggleButton
        quiet
        pressed={!original}
        tip={bTitle}
        aria-keyshortcuts={abKeys?.b}
        onClick={() => onHearOriginal?.(false)}
      >
        <AbLabel word="Edited" letter="B" />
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
            {...props}
            {...tip("Hear options")}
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

type ExpandTimeButtonProps = {
  time: string;
  total: string;
  hasTotal: boolean;
  expandLabel: string;
  onExpand?: () => void;
  buttonRef: RefObject<HTMLButtonElement | null>;
  errorMark: ReactNode;
};

function ExpandTimeButton({
  time,
  total,
  hasTotal,
  expandLabel,
  onExpand,
  buttonRef,
  errorMark,
}: ExpandTimeButtonProps) {
  const clock = hasTotal ? `${time} / ${total}` : time;
  return (
    <button
      ref={buttonRef}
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
  );
}

const LiveExpandTimeButton = memo(function LiveExpandTimeButton({
  useLivePlayhead,
  duration,
  ...rest
}: Omit<ExpandTimeButtonProps, "time"> & {
  useLivePlayhead: () => number;
  duration?: number;
}) {
  const playheadSec = useLivePlayhead();
  const liveTime = transportTimecode(playheadSec, duration ?? 0).current;
  return <ExpandTimeButton {...rest} time={liveTime} />;
});

const LiveNowTime = memo(function LiveNowTime({
  useLivePlayhead,
  duration,
}: {
  useLivePlayhead: () => number;
  duration?: number;
}) {
  const playheadSec = useLivePlayhead();
  return (
    <span className="sys-player-now">
      {transportTimecode(playheadSec, duration ?? 0).current}
    </span>
  );
});

/** The Player in its 56 px bar form and its expanded form. Props only. */
export const Player = memo(function Player(props: PlayerProps) {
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
    useLivePlayhead,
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
        <PlayerStatePills {...props} soloId={soloId} />
      </>
    );
    return (
      // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
      <div
        role="group"
        aria-label="Player"
        className="sys-player-host"
        data-history={props.history ? "" : undefined}
        data-state={state}
        ref={barHostRef}
        onKeyDown={props.onKeyDown}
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
                useLivePlayhead={useLivePlayhead}
              />
            ) : useLivePlayhead ? (
              <LiveExpandTimeButton
                useLivePlayhead={useLivePlayhead}
                duration={duration}
                total={total}
                hasTotal={hasTotal}
                expandLabel={expandLabel}
                onExpand={onExpand}
                buttonRef={barToggleRef}
                errorMark={errorMark}
              />
            ) : (
              <ExpandTimeButton
                time={time}
                total={total}
                hasTotal={hasTotal}
                expandLabel={expandLabel}
                onExpand={onExpand}
                buttonRef={barToggleRef}
                errorMark={errorMark}
              />
            )}
            {expandChevron && onExpand ? (
              <button
                ref={expandRef}
                type="button"
                className="sys-icon-btn sys-player-expand"
                aria-label={expandLabel}
                onClick={onExpand}
                {...tip(expandLabel)}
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
                abKeys={props.abKeys}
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
    // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <section
      aria-labelledby={headingId}
      className="sys-player sys-player--expanded"
      onKeyDown={props.onKeyDown}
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
            onClick={onCollapse}
            {...tip("Collapse player")}
          >
            <SystemIcon name="chevron-down" size={16} />
          </button>
        ) : null}
      </div>
      {useLivePlayhead ? (
        <LiveOverviewStrip
          height={64}
          useLivePlayhead={useLivePlayhead}
          peaks={peaks}
          ticks={ticks}
          duration={props.duration}
          onSeek={props.onSeek}
          onScrub={props.onScrub}
          label="Episode overview"
        />
      ) : (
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
      )}
      <p className="sys-player-readout">
        {onSeekTo ? (
          <TimeGoTo
            time={time}
            total={(props.duration ?? 0) > 0 ? total : undefined}
            duration={duration}
            onSeekTo={onSeekTo}
            unavailable={props.playUnavailable}
            describedBy={statusId}
            useLivePlayhead={useLivePlayhead}
          />
        ) : (
          <>
            {useLivePlayhead ? (
              <LiveNowTime
                useLivePlayhead={useLivePlayhead}
                duration={duration}
              />
            ) : (
              <span className="sys-player-now">{time}</span>
            )}
            {(props.duration ?? 0) > 0 ? (
              <span className="sys-player-total">{` / ${total}`}</span>
            ) : null}
          </>
        )}
        <CutsPill cuts={props.cuts} />
        <SpeedReason speed={props.speed} id={speedReasonId} />
        <StatusLine status={props.status} id={statusId} />
        <PlayerStatePills {...props} soloId={soloId} />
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
            abKeys={props.abKeys}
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
});

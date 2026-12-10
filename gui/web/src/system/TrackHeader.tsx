import {
  type CSSProperties,
  type DragEvent,
  type KeyboardEvent,
  memo,
  useCallback,
  useId,
  useRef,
} from "react";
import { presenceColorVar } from "../presence/colors";
import { muteButtonTitle } from "../tracks/trackMuteCopy";
import type { MuteState } from "../utils/audio";
import { clamp } from "../utils/math";
import { useStableCallback } from "../utils/useStableCallback";
import { useClippedText } from "./clippedText";
import { HoverTip } from "./HoverTip";
import { PersonAvatar } from "./Person";
import { ScrubField } from "./ScrubField";
import { SystemIcon } from "./SystemIcon";
import { useHoverTip } from "./useHoverTip";

export type TrackHeaderForm = "default" | "wide" | "phone";

/** Where a header being dragged stands in the column: the one lifted, or the line a drop would land on. */
export type TrackReorder = "lifted" | "before" | "after";

const TRACK_LEVEL_MIN_DB = -60;
const TRACK_LEVEL_MAX_DB = 12;
const LEVEL_STEP_DB = 0.5;

/** `data-*` attributes (a presence anchor) the host wants on the header's elements. */
export type TrackHeaderAttrs = Readonly<Record<string, string>>;

export type TrackHeaderProps = {
  /** The track's id, first argument of every callback so one function serves every header. */
  id: string;
  name: string;
  /** Index into the eight presence colours; the track's. */
  colorIndex: number;
  /** 168 px column, the 280 px mixer column, or the 56 px phone column with the avatar alone. */
  form?: TrackHeaderForm;
  /** How the track reads for this listener: muted in the mix, for them alone, silent because another track is soloed, or audible. */
  mute?: MuteState;
  solo?: boolean;
  /** Gain in dB. */
  level: number;
  /** The live playback level, 0 to 1, in the avatar's ring and the wide form's meter. */
  playing?: number;
  /** The track's stem is being rebuilt: a hollow ring on the avatar. */
  rebuilding?: boolean;
  /** The track clipped in playback and its light is still lit: a danger ring and a badge on the avatar. */
  clipped?: boolean;
  /** Why the track reads as it does, such as the reasons a stem is out of date: spoken with the other facts and shown in the name's tip. */
  status?: string;
  selected?: boolean;
  /** On the phone: a press on this header now opens the track's details (it is the only selected track and its sheet is closed). Spoken as a hint. */
  pressAgain?: boolean;
  reorder?: TrackReorder;
  index?: number;
  /** Attributes for the header, and for its Mute and Solo buttons, such as presence anchors. */
  anchorProps?: {
    header?: TrackHeaderAttrs;
    mute?: TrackHeaderAttrs;
    solo?: TrackHeaderAttrs;
  };
  /** A guest hears the mix but cannot change it: the level is fixed and a mix mute stays on. */
  readOnly?: boolean;
  /** `additive` is Shift, Ctrl or Cmd held: add the track to the selection. */
  onSelect: (id: string, additive: boolean) => void;
  onMute: (id: string) => void;
  onSolo: (id: string) => void;
  /** A drag, key press or typed value on the level; one gesture is one call. */
  onLevel: (id: string, db: number) => void;
  /** Shift with Up or Down on the select button: move the track one place. */
  onMove?: (id: string, direction: -1 | 1) => void;
  /**
   * A native drag from anywhere on the header except its controls reorders;
   * the column owns the drop.
   */
  onDragStart?: (id: string, event: DragEvent<HTMLDivElement>) => void;
  onDragEnd?: (id: string, event: DragEvent<HTMLDivElement>) => void;
};

/** Memoised on its props: pass a stable `anchorProps` object, not a fresh literal. */
export const TrackHeader = memo(function TrackHeader({
  id,
  name,
  colorIndex,
  form = "default",
  mute = "off",
  solo = false,
  level,
  playing = 0,
  rebuilding = false,
  clipped = false,
  status,
  selected = false,
  pressAgain = false,
  reorder,
  index,
  anchorProps,
  readOnly = false,
  onSelect,
  onMute,
  onSolo,
  onLevel,
  onMove,
  onDragStart,
  onDragEnd,
}: TrackHeaderProps) {
  const statusId = useId();
  const shownStatus = status === "" ? undefined : status;
  const muted = mute === "saved" || mute === "listen";
  const facts = [
    mute === "saved" ? "Muted in the mix" : null,
    mute === "listen" ? "Muted for you only" : null,
    mute === "implied" ? "Silent while another track is soloed" : null,
    solo ? "Soloed" : null,
    rebuilding ? "Rebuilding" : null,
    clipped ? "Clipped in playback" : null,
    pressAgain ? "Press again for track details" : null,
    shownStatus ?? null,
  ].filter((fact) => fact !== null);
  const isSet = mute !== "off" || solo || level !== 0;
  const phone = form === "phone";
  const fromControl = useRef(false);
  const touched = useRef(false);
  const nameRef = useRef<HTMLSpanElement>(null);
  const headerRef = useRef<HTMLDivElement>(null);
  const tip = useHoverTip<HTMLButtonElement>({ delayMs: 400 });
  const { anchor } = tip;
  const besideHeader = useCallback(() => {
    const button = anchor.current;
    const header = headerRef.current;
    if (!button || !header) return null;
    const name = button.getBoundingClientRect();
    const column = header.getBoundingClientRect();
    return {
      left: column.left,
      right: column.right,
      top: name.top,
      bottom: name.bottom,
    };
  }, [anchor]);
  const cut = useClippedText(nameRef, tip.open, name);
  const commitLevel = useStableCallback((db: number) => onLevel(id, db));

  const onKeyDown = (event: KeyboardEvent<HTMLButtonElement>) => {
    tip.keyDown();
    if (!event.shiftKey || !onMove) return;
    const direction =
      event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
    if (direction === 0) return;
    event.preventDefault();
    event.stopPropagation();
    onMove(id, direction);
  };
  const dragStart = (event: DragEvent<HTMLDivElement>) => {
    if (fromControl.current) {
      event.preventDefault();
      return;
    }
    onDragStart?.(id, event);
  };

  return (
    <div
      ref={headerRef}
      className="sys-track"
      data-header-track-id={id}
      {...anchorProps?.header}
      draggable={onDragStart ? true : undefined}
      onPointerDown={(event) => {
        fromControl.current =
          (event.target as Element).closest(".sys-track-controls") !== null;
      }}
      onPointerLeave={tip.handlers.onPointerLeave}
      onDragStart={onDragStart ? dragStart : undefined}
      onDragEnd={onDragEnd ? (event) => onDragEnd(id, event) : undefined}
      data-form={form}
      data-selected={selected || undefined}
      data-mute={mute}
      data-solo={solo || undefined}
      data-set={isSet || undefined}
      data-rebuilding={rebuilding || undefined}
      data-clipped={clipped || undefined}
      data-reorder={reorder}
      style={
        {
          "--sys-track-color": presenceColorVar(colorIndex),
          "--sys-track-level": clamp(playing, 0, 1),
        } as CSSProperties
      }
    >
      <button
        type="button"
        className="sys-track-main"
        ref={tip.setAnchor}
        aria-pressed={selected}
        aria-describedby={facts.length > 0 ? statusId : undefined}
        onPointerDown={(event) => {
          touched.current = event.pointerType === "touch";
          if (event.currentTarget.contains(event.target as Node)) tip.dismiss();
        }}
        onPointerEnter={tip.handlers.onPointerEnter}
        onPointerLeave={tip.leaveTrigger}
        onFocus={tip.handlers.onFocus}
        onBlur={tip.handlers.onBlur}
        onClick={(event) => {
          const inside = event.currentTarget.contains(event.target as Node);
          tip.dismiss(inside && !(touched.current && event.detail > 0));
          onSelect(id, event.shiftKey || event.ctrlKey || event.metaKey);
        }}
        onKeyDown={onKeyDown}
      >
        <span className="sys-track-avatar">
          <PersonAvatar person={{ name, colorIndex }} size={28} drawn />
          {clipped || (form !== "wide" && (muted || solo)) ? (
            <span
              className={
                clipped || phone
                  ? "sys-track-badge"
                  : "sys-track-badge sys-track-badge--mix"
              }
            >
              <SystemIcon
                name={
                  clipped ? "triangle-alert" : muted ? "volume-x" : "headphones"
                }
                size={12}
              />
            </span>
          ) : null}
        </span>
        <span
          ref={nameRef}
          dir="auto"
          data-cut={cut || undefined}
          className={phone ? "sr-only" : "sys-track-name"}
        >
          {name}
        </span>
        {tip.open &&
        reorder === undefined &&
        (cut || shownStatus !== undefined) ? (
          <HoverTip
            id={tip.id}
            anchor={tip.anchor}
            onDismiss={tip.dismiss}
            onShown={tip.onShown}
            onGone={tip.handlers.onPointerLeave}
            rect={besideHeader}
            moves={index}
            beside
          >
            <span className="sys-tip-title" dir="auto">
              {name}
            </span>
            {shownStatus !== undefined ? (
              <span className="sys-tip-detail">{shownStatus}</span>
            ) : null}
          </HoverTip>
        ) : null}
      </button>
      {facts.length > 0 ? (
        <span id={statusId} className="sr-only">
          {facts.join(". ")}
        </span>
      ) : null}
      {phone ? null : (
        <div className="sys-track-controls">
          <button
            type="button"
            className="sys-track-toggle"
            data-kind="mute"
            {...anchorProps?.mute}
            data-state={mute}
            aria-pressed={muted}
            aria-disabled={readOnly && mute === "saved" ? true : undefined}
            aria-label={`Mute ${name}`}
            title={muteButtonTitle(mute, !readOnly)}
            onClick={
              readOnly && mute === "saved" ? undefined : () => onMute(id)
            }
          >
            <SystemIcon name="volume-x" size={16} />
          </button>
          <button
            type="button"
            className="sys-track-toggle"
            data-kind="solo"
            {...anchorProps?.solo}
            aria-pressed={solo}
            aria-label={`Solo ${name}`}
            title={
              solo
                ? "Unsolo. Soloed for you only"
                : "Solo. Solos the track for you only"
            }
            onClick={() => onSolo(id)}
          >
            <SystemIcon name="headphones" size={16} />
          </button>
          <ScrubField
            variant="level"
            label={`${name} level`}
            unit="dB"
            min={TRACK_LEVEL_MIN_DB}
            max={TRACK_LEVEL_MAX_DB}
            step={LEVEL_STEP_DB}
            defaultValue={0}
            value={level}
            readOnly={readOnly}
            onCommit={commitLevel}
          />
          {form === "wide" ? (
            <span className="sys-track-meter" aria-hidden="true">
              <span />
            </span>
          ) : null}
        </div>
      )}
    </div>
  );
});

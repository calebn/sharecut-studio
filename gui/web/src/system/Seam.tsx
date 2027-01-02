import {
  type KeyboardEvent,
  memo,
  type PointerEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { listenForDragInterrupt } from "../hooks/useInterruptCancel";
import { SPACE_PLAYS } from "../keymap/typing";
import { TIP_AREA, type TipSpec, tip } from "../ui/tip";
import { SystemIcon } from "./SystemIcon";

type SeamKind = "cut" | "split";

type SeamFormProps =
  | {
      form: "diamond";
      kind: SeamKind;
      /** What the seam is, with its time: "Cut at 12:04.3". It names the button and heads the tip. */
      label: string;
      /** A second tip line: "2.4 s removed". */
      detail?: string;
    }
  | {
      form: "pill";
      /** The removed length, already formatted: "2.4 s". */
      removed: string;
      /** The words the cut took out, shown in the tip. */
      words?: string;
      /** The cut began in an earlier turn. The pill says so instead of repeating the length. */
      continued?: boolean;
      /** The cut runs on into the next turn. */
      continues?: boolean;
    };

export type SeamRoll = {
  /** The roll's reach in ms either way, read when a drag starts; null when the seam cannot roll. */
  limits: () => { minMs: number; maxMs: number } | null;
  /** One roll of `deltaMs`, saved on release. A promise keeps the preview up until the save settles. */
  onCommit: (deltaMs: number) => void | Promise<unknown>;
  /** Diamond only: the timeline's pixels per second, so the diamond follows the pointer. The pill rolls at the transcript's density. */
  pxPerSec?: number;
  /** Optional lazy reader for `pxPerSec` so zoom changes do not invalidate `roll`. */
  getPxPerSec?: () => number;
  /** The roll in progress in ms, or null when it ends. */
  onPreview?: (deltaMs: number | null) => void;
  /** Whether a press may start a roll; a host that arms touches itself refuses the unarmed ones. */
  acceptsPointer?: (event: PointerEvent<HTMLElement>) => boolean;
};

/** Transcript density: a pixel of drag is 12.5 ms, and 1 ms with Alt held. */
export const SEAM_PX_PER_SEC = 80;
export const SEAM_FINE_SCALE = 12.5;
const SEAM_DRAG_THRESHOLD_PX = 4;
const NO_ROLL: SeamRoll = { limits: () => null, onCommit: () => undefined };

export type SeamProps = SeamFormProps & {
  /** Drag a pill's either edge or the diamond itself to roll the seam, Alt with an arrow key to roll it 1 ms. */
  roll?: SeamRoll;
  selected?: boolean;
  /** Data attributes the host marks the button with, such as the timeline's hit-target props. */
  hit?: Readonly<Record<`data-${string}`, string>>;
  onSelect: () => void;
  /** For a host that moves focus among its marks, as the Script pane does among its words. */
  onKeyDown?: (event: KeyboardEvent<HTMLButtonElement>) => void;
  /** With `onKeyDown`, the roving tab stop: 0 for the one stop, -1 for the rest. Left out, the button is a tab stop of its own. */
  tabIndex?: number;
};

function pillName(props: Extract<SeamProps, { form: "pill" }>): string {
  if (props.continued) {
    return props.continues
      ? "Cut, continued from the previous turn and on into the next"
      : "Cut, continued from the previous turn";
  }
  return props.continues
    ? `Cut, ${props.removed} removed, continues in the next turn`
    : `Cut, ${props.removed} removed`;
}

const readout = (ms: number, stepMs: number) => {
  const digits = stepMs < 1 && Math.abs(ms) < 10 ? 1 : 0;
  return `${ms < 0 ? "−" : "+"}${Math.abs(ms).toFixed(digits)} ms`;
};

type RollDrag = {
  id: number;
  originX: number;
  lastX: number;
  ms: number;
  moved: boolean;
  lo: number;
  hi: number;
  stopListening?: () => void;
};

type RollState = {
  drag: RollDrag | null;
  moved: boolean;
  interruptWatch: AbortController | null;
  preview: SeamRoll["onPreview"];
};

function SeamDragCleanup({ stateRef }: { stateRef: { current: RollState } }) {
  useEffect(
    () => () => {
      const s = stateRef.current;
      s.interruptWatch?.abort();
      s.interruptWatch = null;
      if (s.drag) {
        s.drag.stopListening?.();
        s.drag = null;
        s.preview?.(null);
      }
    },
    [stateRef],
  );
  return null;
}

type RollOpts = { roll: SeamRoll; onTap?: () => void; stepMs: number };

type RollGestureView = { dragging: boolean; shown: number | null };
const IDLE_ROLL_VIEW: RollGestureView = { dragging: false, shown: null };

function commitRollPointerUp(
  stateRef: { current: RollState },
  optsRef: { current: RollOpts },
  setView: React.Dispatch<React.SetStateAction<RollGestureView>>,
  stopWatch: () => void,
  event: PointerEvent<HTMLElement>,
) {
  const s = stateRef.current;
  const d = s.drag;
  if (!d || d.id !== event.pointerId) return;
  stopWatch();
  s.drag = null;
  setView(IDLE_ROLL_VIEW);
  s.moved = d.moved;
  const { roll, onTap, stepMs } = optsRef.current;
  const ms = Math.round(d.ms / stepMs) * stepMs;
  if (!d.moved) {
    roll.onPreview?.(null);
    onTap?.();
  } else if (ms !== 0) {
    const saving = roll.onCommit(Math.round(ms * 10) / 10);
    void Promise.resolve(saving).finally(() => roll.onPreview?.(null));
  } else {
    roll.onPreview?.(null);
  }
}

function attachRollTargetListeners(
  target: HTMLElement,
  move: (event: PointerEvent<HTMLElement>) => void,
  up: (event: PointerEvent<HTMLElement>) => void,
  end: () => void,
) {
  const onMove = (e: globalThis.PointerEvent) =>
    move(e as unknown as PointerEvent<HTMLElement>);
  const onUp = (e: globalThis.PointerEvent) =>
    up(e as unknown as PointerEvent<HTMLElement>);
  target.addEventListener("pointermove", onMove);
  target.addEventListener("pointerup", onUp);
  target.addEventListener("pointercancel", end);
  target.addEventListener("lostpointercapture", end);
  return () => {
    target.removeEventListener("pointermove", onMove);
    target.removeEventListener("pointerup", onUp);
    target.removeEventListener("pointercancel", end);
    target.removeEventListener("lostpointercapture", end);
  };
}

function createRollControls(
  stateRef: { current: RollState },
  optsRef: { current: RollOpts },
  setView: React.Dispatch<React.SetStateAction<RollGestureView>>,
) {
  const stopWatch = () => {
    const s = stateRef.current;
    s.interruptWatch?.abort();
    s.interruptWatch = null;
    s.drag?.stopListening?.();
  };
  const end = () => {
    const s = stateRef.current;
    stopWatch();
    s.drag = null;
    setView(IDLE_ROLL_VIEW);
    optsRef.current.roll.onPreview?.(null);
  };
  const cancel = () => {
    const s = stateRef.current;
    if (!s.drag) return false;
    s.moved = true;
    end();
    return true;
  };
  const move = (event: PointerEvent<HTMLElement>) => {
    const d = stateRef.current.drag;
    if (!d || d.id !== event.pointerId) return;
    if (
      !d.moved &&
      Math.abs(event.clientX - d.originX) < SEAM_DRAG_THRESHOLD_PX
    )
      return;
    d.moved = true;
    const { roll, stepMs } = optsRef.current;
    const pxPerSec = roll.getPxPerSec?.() ?? roll.pxPerSec ?? SEAM_PX_PER_SEC;
    const scale = pxPerSec * (event.altKey ? SEAM_FINE_SCALE : 1);
    d.ms = Math.min(
      d.hi,
      Math.max(d.lo, d.ms + ((event.clientX - d.lastX) / scale) * 1000),
    );
    d.lastX = event.clientX;
    const rounded = Math.round(d.ms / stepMs) * stepMs;
    setView((prev) =>
      prev.shown === rounded && prev.dragging
        ? prev
        : { dragging: true, shown: rounded },
    );
    roll.onPreview?.(rounded);
  };
  const up = (event: PointerEvent<HTMLElement>) =>
    commitRollPointerUp(stateRef, optsRef, setView, stopWatch, event);
  const down = (event: PointerEvent<HTMLElement>) => {
    const s = stateRef.current;
    const { roll } = optsRef.current;
    if (event.button !== 0 || s.drag) return;
    if (roll.acceptsPointer && !roll.acceptsPointer(event)) return;
    const limits = roll.limits();
    if (!limits) return;
    const target = event.currentTarget;
    target.setPointerCapture?.(event.pointerId);
    target
      .closest(".sys-seam")
      ?.querySelector<HTMLElement>(".sys-seam-hit")
      ?.focus({ preventScroll: true });
    s.moved = false;
    stopWatch();
    const watch = new AbortController();
    s.interruptWatch = watch;
    listenForDragInterrupt(() => {
      const d = s.drag;
      if (!d) return;
      s.moved = d.moved;
      end();
    }, watch.signal);
    s.drag = {
      id: event.pointerId,
      originX: event.clientX,
      lastX: event.clientX,
      ms: 0,
      moved: false,
      lo: limits.minMs,
      hi: limits.maxMs,
      stopListening: attachRollTargetListeners(target, move, up, end),
    };
    setView({ dragging: true, shown: null });
  };
  return {
    cancel,
    handlers: {
      onPointerDown: down,
      onPointerMove: move,
      onPointerUp: up,
      onPointerCancel: end,
    },
  };
}

function useRollGesture(roll: SeamRoll, onTap?: () => void) {
  const [view, setView] = useState<RollGestureView>(IDLE_ROLL_VIEW);
  const stepMs = roll.pxPerSec || roll.getPxPerSec ? 0.1 : 1;
  const stateRef = useRef<RollState>({
    drag: null,
    moved: false,
    interruptWatch: null,
    preview: roll.onPreview,
  });
  stateRef.current.preview = roll.onPreview;
  const optsRef = useRef<RollOpts>({ roll, onTap, stepMs });
  optsRef.current = { roll, onTap, stepMs };
  const controlsRef = useRef<ReturnType<typeof createRollControls> | null>(
    null,
  );
  const ensureControls = () =>
    (controlsRef.current ??= createRollControls(stateRef, optsRef, setView));
  const [handlers] = useState(() => ({
    onPointerDown: (event: PointerEvent<HTMLElement>) =>
      ensureControls().handlers.onPointerDown(event),
    onPointerMove: (event: PointerEvent<HTMLElement>) =>
      controlsRef.current?.handlers.onPointerMove(event),
    onPointerUp: (event: PointerEvent<HTMLElement>) =>
      controlsRef.current?.handlers.onPointerUp(event),
    onPointerCancel: () => controlsRef.current?.handlers.onPointerCancel(),
  }));
  return {
    shown: view.shown,
    dragging: view.dragging,
    stateRef,
    stepMs,
    cancel: () => controlsRef.current?.cancel() ?? false,
    consumeMoved: () => {
      const was = stateRef.current.moved;
      stateRef.current.moved = false;
      return was;
    },
    handlers,
  };
}

function RollReadout({ ms, stepMs }: { ms: number; stepMs: number }) {
  return (
    <>
      <span className="sys-seam-readout" aria-hidden="true">
        {readout(ms, stepMs)}
      </span>
      <span className="sr-only" role="status">
        {`Roll seam ${readout(ms, stepMs)}`}
      </span>
    </>
  );
}

function tipOfSeam(props: SeamProps): TipSpec | undefined {
  const lines =
    props.form === "diamond"
      ? { text: props.label, detail: props.detail }
      : props.words
        ? {
            text: props.continued ? "Cut continued" : `Cut ${props.removed}`,
            detail: props.words,
          }
        : undefined;
  return lines && { ...lines, side: "above", drawnOnly: true };
}

function RollEdges({
  gesture,
}: {
  gesture: ReturnType<typeof useRollGesture>;
}) {
  return (
    <>
      {(["left", "right"] as const).map((side) => (
        <span
          key={side}
          className="sys-seam-edge"
          data-side={side}
          aria-hidden="true"
          onPointerDown={gesture.handlers.onPointerDown}
          onMouseDown={(event) => event.preventDefault()}
        />
      ))}
    </>
  );
}

function SeamBody({
  props,
  wordsId,
}: {
  props: SeamProps;
  wordsId: string | undefined;
}) {
  const { selected = false, onSelect, onKeyDown, tabIndex, roll, hit } = props;
  const diamond = props.form === "diamond";
  const gesture = useRollGesture(
    roll ?? NO_ROLL,
    diamond ? undefined : onSelect,
  );
  const rollHandlers = diamond && roll ? gesture.handlers : undefined;
  const name = diamond
    ? props.detail
      ? `${props.label}, ${props.detail}`
      : props.label
    : pillName(props);
  return (
    <span
      className="sys-seam"
      data-form={props.form}
      data-kind={diamond ? props.kind : "cut"}
      {...TIP_AREA}
    >
      {gesture.dragging ? (
        <SeamDragCleanup stateRef={gesture.stateRef} />
      ) : null}
      <button
        type="button"
        className="sys-seam-hit"
        {...SPACE_PLAYS}
        aria-label={name}
        aria-pressed={selected}
        {...tip(
          tipOfSeam(props),
          wordsId ? { "aria-describedby": wordsId } : undefined,
        )}
        tabIndex={tabIndex}
        onClick={() => {
          if (!(diamond && gesture.consumeMoved())) onSelect();
        }}
        {...hit}
        onPointerDown={rollHandlers?.onPointerDown}
        onKeyDown={(event) => {
          gesture.consumeMoved();
          if (event.key === "Escape" && gesture.cancel()) {
            event.preventDefault();
            event.stopPropagation();
            return;
          }
          if (
            roll &&
            event.altKey &&
            !event.shiftKey &&
            (event.key === "ArrowLeft" || event.key === "ArrowRight")
          ) {
            event.preventDefault();
            // A held key would otherwise save and undo once per repeat.
            if (event.repeat) return;
            const limits = roll.limits();
            const ms = event.key === "ArrowLeft" ? -1 : 1;
            if (limits && ms >= limits.minMs && ms <= limits.maxMs)
              void roll.onCommit(ms);
            return;
          }
          onKeyDown?.(event);
        }}
      >
        {diamond ? (
          <span className="sys-seam-diamond" aria-hidden="true" />
        ) : (
          <>
            <SystemIcon name="scissors" size={12} />
            <span aria-hidden="true">
              {props.continued ? "continued" : props.removed}
            </span>
          </>
        )}
      </button>
      {roll && !diamond ? <RollEdges gesture={gesture} /> : null}
      {gesture.shown !== null ? (
        <RollReadout ms={gesture.shown} stepMs={gesture.stepMs} />
      ) : null}
      {props.form === "pill" && props.words && wordsId ? (
        <span id={wordsId} className="sr-only">
          {props.words}
        </span>
      ) : null}
    </span>
  );
}

export function SeamDiamondView(
  props: Extract<SeamProps, { form: "diamond" }>,
) {
  return <SeamBody props={props} wordsId={undefined} />;
}

function SeamPill(props: Extract<SeamProps, { form: "pill" }>) {
  const wordsId = useId();
  return <SeamBody props={props} wordsId={props.words ? wordsId : undefined} />;
}

export const Seam = memo(function Seam(props: SeamProps) {
  if (props.form === "pill") {
    return <SeamPill {...props} />;
  }
  return <SeamBody props={props} wordsId={undefined} />;
});

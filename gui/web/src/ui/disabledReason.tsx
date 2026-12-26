import {
  type ButtonHTMLAttributes,
  type KeyboardEvent,
  type KeyboardEventHandler,
  type MouseEvent,
  type ReactNode,
  useId,
} from "react";
import {
  type DisabledReason,
  unavailableReason,
} from "../utils/disabledReason";
import { type Described, type TipSpec, tip, tipUnless } from "./tip";

export type { DisabledReason } from "../utils/disabledReason";
export {
  isUnavailable,
  selfWait,
  unavailableReason,
} from "../utils/disabledReason";

/**
 * A shared control is disabled only by giving the reason. Its props omit the
 * native `disabled`, so a dead control without an explanation does not
 * type-check (docs/communication-philosophy.md, "Gated actions are disabled
 * with the reason in place"). Write the reason as what is missing and what to
 * do, for example "Add a name to save."
 *
 * A string is a gate: the control renders `aria-disabled`, stays in the Tab
 * order, does nothing when pressed, and shows the reason on keyboard focus. Use
 * it for every lock, including one another control may have caused.
 * `selfWait(...)` keeps native `disabled`, only for the control whose own press
 * or submit sent the request it waits on. A caller's `onKeyDown` that acts on
 * its own must check the reason itself.
 *
 * The reason is the control's tip and its description, unless the caller points
 * `aria-describedby` at a visible note.
 * Place that visible note beside the control where there is room (touch has no
 * hover).
 */
export type DisabledReasonProps = {
  disabledReason?: DisabledReason;
};

/** Reason for a control that waits on an action already running. */
export const BUSY_REASON = "Wait for the current action to finish.";

/** A gate's click: no action, no form submit, and no parent row hears it. */
function swallow(event: MouseEvent) {
  event.preventDefault();
  event.stopPropagation();
}

/** Holding Enter is one press. A native button would click on every repeat. */
const oncePerPress =
  (onKeyDown?: KeyboardEventHandler<HTMLButtonElement>) =>
  (event: KeyboardEvent<HTMLButtonElement>) => {
    if (event.repeat && event.key === "Enter") event.preventDefault();
    onKeyDown?.(event);
  };

/** A press on a gate leaves focus where it was, as on a native disabled button. */
function keepFocus(event: MouseEvent) {
  event.preventDefault();
}

/**
 * A button's props with its reason applied. Spread the result last. A
 * `selfWait` renders native `disabled` and leaves the handlers alone. A gate
 * renders `aria-disabled`, swallows the click, keeps a mouse press from taking
 * focus and drops the caller's handlers a press would reach. Pointer release,
 * keydown, focus and blur stay, so a hold can end and arrows and Escape work.
 * An enabled button clicks once however long Enter is held.
 *
 * `tip` is the control's tip while it can run. `shown` is its visible text, which
 * a reason that repeats it does not describe twice. `own` is the control's own
 * description, for props whose `aria-describedby` already holds a tip's id.
 */
export function gateProps<P extends ButtonHTMLAttributes<HTMLButtonElement>>(
  reason: DisabledReason | null | undefined,
  props: P,
  {
    tip: idle,
    shown,
    own = props,
  }: { tip?: TipSpec; shown?: string; own?: Described } = {},
): P {
  const text = unavailableReason(reason);
  if (text === undefined) {
    return {
      ...props,
      ...tip(idle, own),
      onKeyDown: oncePerPress(props.onKeyDown),
    };
  }
  const said = tipUnless(text, shown, own);
  if (typeof reason !== "string") {
    return { ...props, disabled: true, ...said };
  }
  const {
    onClickCapture: _capture,
    onDoubleClick: _double,
    onMouseDown: _mouse,
    onPointerDown: _pointer,
    ...kept
  } = props;
  return {
    ...(kept as P),
    "aria-disabled": true,
    onClick: swallow,
    onMouseDown: keepFocus,
    ...said,
  };
}

/**
 * A visible note for a disabled control's reason, wired to the control with
 * `aria-describedby`. Place `note` beside the control and spread
 * `describedBy` onto it. Both are absent when there is no reason. Pass
 * `live` for a reason that can appear or change while the page is open: the
 * note then sits in an always-mounted `role="status"` container, so a reason
 * that appears is announced, and is rendered after the control's row, not in it.
 */
export function useDisabledReasonNote(
  reason: DisabledReason | null | undefined,
  className = "export-dialog-note",
  live = false,
): {
  note: ReactNode;
  describedBy: { "aria-describedby": string } | Record<string, never>;
} {
  const id = useId();
  const text = unavailableReason(reason);
  const note =
    text === undefined ? null : (
      <p id={id} className={className}>
        {text}
      </p>
    );
  return {
    // A live region has to exist before its text does, or a screen reader
    // misses the first reason: keep the empty container mounted and fill it.
    note: live ? <div role="status">{note}</div> : note,
    describedBy: text === undefined ? {} : { "aria-describedby": id },
  };
}

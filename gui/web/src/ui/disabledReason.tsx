import { type ButtonHTMLAttributes, type ReactNode, useId } from "react";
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

/**
 * A button's props with its reason applied. Spread the result last. A gate and a
 * `selfWait` both render native `disabled` with the reason as the tip. Handlers
 * are returned unchanged; native `disabled` is what keeps them from firing.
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
  return text === undefined
    ? { ...props, ...tip(idle, own) }
    : { ...props, disabled: true, ...tipUnless(text, shown, own) };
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

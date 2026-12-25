import { type ReactNode, useId } from "react";
import { unavailableReason } from "../utils/disabledReason";
import { type Described, tip } from "./tip";

export { isUnavailable, unavailableReason } from "../utils/disabledReason";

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
  disabledReason?: string;
};

/** Reason for a control that waits on an action already running. */
export const BUSY_REASON = "Wait for the current action to finish.";

export function disabledAttrs(
  reason: string | null | undefined,
  own?: Described,
) {
  const normalized = unavailableReason(reason);
  return normalized === undefined
    ? tip(null, own)
    : { disabled: true, ...tip(normalized, own) };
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
  reason: string | null | undefined,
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

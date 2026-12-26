import { useEffect, useId, useRef } from "react";
import { Button } from "../ui";
import { unavailableReason } from "../ui/disabledReason";
import {
  DECLINED_TEXT,
  type DeclinedSeat,
  declinedPeek,
  type JoinBlocker,
  STORAGE_BLOCKED_TEXT,
  storageSeenLine,
} from "./joinSheetModel";
import type { RoomPhase } from "./roomPhase";
import { SystemIcon } from "./SystemIcon";

export type DeclinedScrimProps = {
  phase: RoomPhase;
  seat: DeclinedSeat;
  /** Opens the Join sheet at the consent step. */
  onJoin: () => void;
  /** The looking-in line, shown directly on top of the bar. */
  lookingIn?: string | null;
  blocker?: JoinBlocker;
};

function blockedLine(phase: RoomPhase): string {
  return phase.kind === "live" || phase.kind === "paused"
    ? STORAGE_BLOCKED_TEXT.live
    : STORAGE_BLOCKED_TEXT.declined;
}

/**
 * The Declined phase over the room: a dim layer and a bottom peek bar. The
 * room stays visible behind it, and the bar says the viewer is not being
 * recorded. A guest's Join recording waits for the room to be waiting again; a
 * producer's Join to listen never waits. When the scrim appears it takes
 * focus, because the room behind it goes inert: the Join button when it works,
 * the bar itself while it is held.
 */
export function DeclinedScrim({
  phase,
  seat,
  onJoin,
  lookingIn,
  blocker,
}: DeclinedScrimProps) {
  const blocked = blocker?.unavailable ? blocker : undefined;
  const text = DECLINED_TEXT[seat];
  const { disabledReason } = declinedPeek(phase, seat);
  const reason = blocked ? blocked.text : unavailableReason(disabledReason);
  const seen = blocked ? storageSeenLine(blocked.seenBy) : null;
  const lineId = useId();
  const reasonId = useId();
  const panelRef = useRef<HTMLElement>(null);
  // Only on entry: a phase change while declined must not pull focus back.
  useEffect(() => {
    const panel = panelRef.current;
    if (!panel) return;
    (
      panel.querySelector<HTMLElement>(
        "button:not(:disabled, [aria-disabled='true'])",
      ) ?? panel
    ).focus();
  }, []);
  return (
    <div className="sys-declined">
      <div className="sys-declined-scrim" aria-hidden="true" />
      <section
        ref={panelRef}
        tabIndex={reason !== undefined ? 0 : -1}
        className="sys-declined-panel"
        aria-label={blocked ? STORAGE_BLOCKED_TEXT.label : text.label}
      >
        {lookingIn ? (
          <p className="sys-declined-looking-in">
            <SystemIcon name="eye" size={16} />
            {lookingIn}
          </p>
        ) : null}
        <div className="sys-declined-bar">
          <SystemIcon name={blocked ? "ban" : text.glyph} size={20} />
          <div className="sys-declined-text">
            <p id={lineId} className="sys-declined-line">
              {blocked ? blockedLine(phase) : text.line}
            </p>
            {reason !== undefined ? (
              <p id={reasonId} className="sys-declined-reason">
                {reason}
              </p>
            ) : null}
            {seen ? <p className="sys-declined-reason">{seen}</p> : null}
          </div>
          {blocked ? null : (
            <Button
              variant="primary"
              disabledReason={reason}
              aria-describedby={
                reason !== undefined ? `${lineId} ${reasonId}` : lineId
              }
              onClick={onJoin}
            >
              {text.join}
            </Button>
          )}
        </div>
      </section>
    </div>
  );
}

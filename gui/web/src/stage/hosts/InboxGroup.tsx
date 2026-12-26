import { useId } from "react";
import {
  GROUP_HEADING,
  type GroupRow,
  REMOVED_GUESTS_HEADING,
} from "../../record";
import { InboxCheckedLine, InboxLines } from "./InboxLines";
import { StopAddingAudio } from "./StopAddingAudio";

export type InboxGroupProps = {
  rows: readonly GroupRow[];
  checkedAt: string | null;
  /** The row being refused, as ``sessionId:participantId``. */
  busyKey?: string | null;
  onStopAddingAudio?: (
    sessionId: string,
    participantId: string,
    name: string,
  ) => Promise<void> | void;
};

/**
 * Recordings in temporary storage that no ended session's card carries, and the
 * removed guests the host has stopped.
 */
export function InboxGroup({
  rows,
  checkedAt,
  busyKey = null,
  onStopAddingAudio,
}: InboxGroupProps) {
  const headingId = useId();
  if (rows.length === 0) {
    return null;
  }
  const stored = rows.some((row) => row.lines.length > 0);
  return (
    <section
      className="stage-host-section stage-host-record-empty"
      aria-labelledby={headingId}
    >
      <h2 id={headingId} className="stage-host-title">
        {stored ? GROUP_HEADING : REMOVED_GUESTS_HEADING}
      </h2>
      <ul className="stage-host-list">
        {rows.map(({ key, title, lines, removed }) => (
          <li key={key} className="stage-host-note stage-host-participant">
            <div className="stage-host-participant-head stage-host-inbox-title">
              <span>{title}</span>
            </div>
            <InboxLines lines={lines} />
            {removed && onStopAddingAudio ? (
              <StopAddingAudio
                name={removed.name}
                audio={removed.audio}
                busy={busyKey === key}
                onStop={() =>
                  void onStopAddingAudio(
                    removed.sessionId,
                    removed.participantId,
                    removed.name,
                  )
                }
              />
            ) : null}
          </li>
        ))}
      </ul>
      <InboxCheckedLine at={stored ? checkedAt : null} />
    </section>
  );
}

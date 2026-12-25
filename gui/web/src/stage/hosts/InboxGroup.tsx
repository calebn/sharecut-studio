import { useId } from "react";
import { GROUP_HEADING, type GroupRow } from "../../record";
import { InboxCheckedLine, InboxLines } from "./InboxLines";

export type InboxGroupProps = {
  rows: readonly GroupRow[];
  checkedAt: string | null;
};

/** Recordings in temporary storage that no ended session's card carries. */
export function InboxGroup({ rows, checkedAt }: InboxGroupProps) {
  const headingId = useId();
  if (rows.length === 0) {
    return null;
  }
  return (
    <section
      className="stage-host-section stage-host-record-empty"
      aria-labelledby={headingId}
    >
      <h2 id={headingId} className="stage-host-title">
        {GROUP_HEADING}
      </h2>
      <ul className="stage-host-list">
        {rows.map((row) => (
          <li key={row.key} className="stage-host-note stage-host-participant">
            <div className="stage-host-participant-head stage-host-inbox-title">
              <span>{row.title}</span>
            </div>
            <InboxLines lines={row.lines} />
          </li>
        ))}
      </ul>
      <InboxCheckedLine at={checkedAt} />
    </section>
  );
}

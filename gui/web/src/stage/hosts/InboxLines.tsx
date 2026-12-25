import {
  deletedByLead,
  type InboxLine,
  inboxDate,
  lastCheckedLine,
} from "../../record";
import { StatusGlyph } from "../../system/StatusGlyph";

/** One paragraph per thing in temporary storage: what it is, what to do, when it goes. */
export function InboxLines({
  lines,
  idFor,
}: {
  lines: readonly InboxLine[];
  /** Ids for lines a control is described by. */
  idFor?: (index: number) => string;
}) {
  return lines.map((line, index) => (
    <p
      key={line.key}
      id={idFor?.(index)}
      className="stage-host-note stage-host-participant-detail stage-host-inbox-line"
    >
      {line.attention ? (
        <>
          <StatusGlyph state="needs-you" text="Needs attention" colon />{" "}
        </>
      ) : null}
      {line.text} {line.next === null ? null : `${line.next} `}
      {deletedByLead(line)}{" "}
      <time dateTime={line.deleteBy}>{inboxDate(line.deleteBy)}</time>.
    </p>
  ));
}

/** When the lines above were last true; null when no pass has been read. */
export function InboxCheckedLine({ at }: { at: string | null | undefined }) {
  return at ? <p className="stage-host-note">{lastCheckedLine(at)}</p> : null;
}

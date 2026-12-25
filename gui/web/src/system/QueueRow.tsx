import type { CSSProperties, ReactNode } from "react";
import { Avatar } from "../ui";
import { tip } from "../ui/tip";
import { type DecisionKind, KIND_META } from "./decisionKinds";
import { SystemIcon } from "./SystemIcon";
import { SWIPE_IGNORE_ROW, useSwipeDecision } from "./useSwipeDecision";
import { iconOf } from "./verbDisplay";

export type QueueRowResult = {
  result: "applied" | "kept";
  /** "Cut 0.8 s", "Kept". */
  text: string;
};

export type QueueRowProps = {
  kind: DecisionKind;
  /** The Suggestion drawing for a proposal, or the quoted comment. */
  snippet: ReactNode;
  /** "18:36". A session-level comment has none: no time chip, read as "session comment". */
  time?: string;
  /** Read before the time chip, unseen: "Take 2" where the list's own heading shows it. */
  timeContext?: string;
  /** Saved seconds ("0.8 s") or a reply count ("2 replies"). */
  value?: string;
  selected?: boolean;
  /** A comment row shows who wrote it instead of the kind glyph. */
  author?: { name: string; colorIndex?: number };
  unread?: boolean;
  /** The full text of a snippet the row clips, shown as the row button's tooltip. */
  fullText?: string;
  /** Host and producers only: a lock after the snippet, named in the row. */
  restricted?: boolean;
  /** Waiting to send: the guest is offline. */
  offline?: boolean;
  decided?: QueueRowResult;
  onSelect?: () => void;
  /** Swipe right does the primary and left keeps. */
  onVerb?: () => void;
  onKeep?: () => void;
};

const RESULT_ICON = {
  applied: iconOf("approve"),
  kept: iconOf("keep"),
} as const;

/** 56 px. A decided row is one quiet line with its result. */
export function QueueRow({
  kind,
  snippet,
  time,
  timeContext,
  value,
  selected = false,
  author,
  unread = false,
  fullText,
  restricted = false,
  offline = false,
  decided,
  onSelect,
  onVerb,
  onKeep,
}: QueueRowProps) {
  const swipe = useSwipeDecision(
    { verb: onVerb, keep: onKeep },
    {
      disabled: decided !== undefined || (!onVerb && !onKeep),
      ignore: SWIPE_IGNORE_ROW,
    },
  );
  const meta = KIND_META[kind];
  if (decided) {
    const Row = onSelect ? "button" : "div";
    return (
      <Row
        className="sys-queue-row sys-queue-row--decided"
        data-kind={kind}
        {...(onSelect && {
          type: "button" as const,
          onClick: onSelect,
          "aria-label": [
            // The visible text first, time chip included (label in name).
            time !== undefined ? `${decided.text} ${time}` : decided.text,
            author?.name,
            typeof snippet === "string" ? snippet : "",
          ]
            .filter(Boolean)
            .join(", "),
          "aria-current": selected ? ("true" as const) : undefined,
          "data-selected": selected || undefined,
        })}
      >
        <SystemIcon name={RESULT_ICON[decided.result]} size={16} />
        <span className="sys-queue-decided-text">{decided.text}</span>
        {time !== undefined ? (
          <>
            {" "}
            <span className="sys-mono sys-queue-time">{time}</span>
          </>
        ) : null}
      </Row>
    );
  }
  const offset = swipe.drag
    ? ({ "--swipe-x": `${swipe.drag.dx}px` } as CSSProperties)
    : undefined;
  return (
    <div
      className="sys-queue-row"
      data-kind={kind}
      data-selected={selected || undefined}
      data-swipe={swipe.drag?.committed ? swipe.drag.intent : undefined}
      style={offset}
      {...swipe.bind}
    >
      <button
        type="button"
        className="sys-queue-main"
        aria-current={selected ? "true" : undefined}
        onClick={() => {
          if (!swipe.wasDrag()) onSelect?.();
        }}
        {...tip(fullText)}
      >
        <span className="sys-queue-lead">
          {author ? (
            <Avatar
              name={author.name}
              colorIndex={author.colorIndex}
              size="sm"
            />
          ) : (
            <SystemIcon
              name={meta.icon}
              size={16}
              label={meta.label}
              {...tip({ text: meta.label, drawnOnly: true })}
            />
          )}
        </span>
        <span className="sys-queue-snippet" dir="auto">
          {snippet}
        </span>
        {restricted ? (
          <>
            <SystemIcon
              name="lock"
              size={14}
              className="sys-queue-restricted"
            />
            <span className="sr-only">Host and producers only</span>
          </>
        ) : null}
        <span className="sys-queue-meta">
          {time !== undefined && timeContext ? (
            <>
              {/* One text node, so the name reads "Take 2, 0:10" in every engine. */}
              <span className="sr-only">{`${timeContext}, ${time}`}</span>
              <span className="sys-mono sys-queue-time" aria-hidden="true">
                {time}
              </span>
            </>
          ) : time !== undefined ? (
            <span className="sys-mono sys-queue-time">{time}</span>
          ) : (
            <span className="sr-only">session comment</span>
          )}
          {value ? (
            <span className="sys-mono sys-queue-value">{value}</span>
          ) : null}
        </span>
        {unread ? (
          <span className="sys-queue-unread" role="img" aria-label="Unread" />
        ) : null}
        {offline ? (
          <SystemIcon
            name="clock"
            size={14}
            label="Waiting to send"
            className="sys-tone-warning"
            {...tip({ text: "Waiting to send", drawnOnly: true })}
          />
        ) : null}
      </button>
    </div>
  );
}

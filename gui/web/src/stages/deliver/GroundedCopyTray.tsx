import { useId } from "react";
import { StatusRow } from "../../system/StatusRow";
import type {
  ClipCopyProposal,
  ShowNoteBulletProposal,
} from "../../types/groundedCopy";
import { Button } from "../../ui";
import { useDisabledReasonNote } from "../../ui/disabledReason";
import type { GroundedCopyData } from "./useGroundedCopy";

type Props = {
  copy: GroundedCopyData;
  onPlayAt?: (atSec: number) => void;
  onCopyText: (text: string, what: string) => void;
};

const UNGROUNDED_REASON =
  "Resolve grounding issues before accepting this proposal.";

function plural(count: number, noun: string): string {
  return count === 1 ? `1 ${noun}` : `${count} ${noun}s`;
}

function GroundingIssues({
  issues,
}: {
  issues: readonly { kind: string; token: string; message: string }[];
}) {
  if (issues.length === 0) return null;
  return (
    <ul className="fd-copy-issues" aria-label="Grounding issues">
      {issues.map((issue) => (
        <li
          key={`${issue.kind}:${issue.token}:${issue.message}`}
          className="fd-copy-issue"
        >
          {issue.message}
        </li>
      ))}
    </ul>
  );
}

function NoteProposalRow({
  item,
  busy,
  onAccept,
  onReject,
  onPlayAt,
}: {
  item: ShowNoteBulletProposal;
  busy: boolean;
  onAccept: (id: string) => void;
  onReject: (id: string) => void;
  onPlayAt?: (atSec: number) => void;
}) {
  const blocked = busy
    ? "Updating proposal…"
    : item.grounded
      ? undefined
      : UNGROUNDED_REASON;
  const reason = useDisabledReasonNote(blocked);
  const accepted = item.status === "accepted";
  return (
    <li
      className="fd-copy-item"
      data-grounded={item.grounded ? "true" : "false"}
      data-kind={item.kind}
    >
      <div className="fd-copy-item-head">
        {onPlayAt ? (
          <button
            type="button"
            className="fd-copy-clock fd-copy-clock--link sys-mono"
            aria-label={`Play from ${item.clock}`}
            onClick={() => onPlayAt(item.at_sec)}
          >
            {item.clock}
          </button>
        ) : (
          <span className="fd-copy-clock sys-mono">{item.clock}</span>
        )}
        {item.kind === "link_callout" ? (
          <span className="fd-copy-tag fd-copy-tag--callout">Link callout</span>
        ) : null}
        <span
          className={
            item.grounded
              ? "fd-copy-tag fd-copy-tag--ok"
              : "fd-copy-tag fd-copy-tag--warn"
          }
        >
          {item.grounded ? "Grounded" : "Needs check"}
        </span>
      </div>
      <p className="fd-copy-text">{item.text}</p>
      {item.source_quote ? (
        <blockquote className="fd-copy-quote">“{item.source_quote}”</blockquote>
      ) : null}
      <GroundingIssues issues={item.grounding_issues} />
      <div className="fd-copy-item-actions">
        {accepted ? null : (
          <Button
            disabledReason={blocked}
            {...reason.describedBy}
            onClick={() => onAccept(item.id)}
          >
            Accept
          </Button>
        )}
        <Button
          disabledReason={busy ? "Updating proposal…" : undefined}
          onClick={() => onReject(item.id)}
        >
          {accepted ? "Remove from notes" : "Reject"}
        </Button>
      </div>
      {accepted ? null : reason.note}
    </li>
  );
}

function ClipProposalRow({
  item,
  busy,
  onAccept,
  onReject,
  onPlayAt,
}: {
  item: ClipCopyProposal;
  busy: boolean;
  onAccept: (id: string) => void;
  onReject: (id: string) => void;
  onPlayAt?: (atSec: number) => void;
}) {
  const blocked = busy
    ? "Updating proposal…"
    : item.grounded
      ? undefined
      : UNGROUNDED_REASON;
  const reason = useDisabledReasonNote(blocked);
  return (
    <li
      className="fd-copy-item"
      data-grounded={item.grounded ? "true" : "false"}
    >
      <div className="fd-copy-item-head">
        {onPlayAt ? (
          <button
            type="button"
            className="fd-copy-clock fd-copy-clock--link sys-mono"
            aria-label={`Play clip at ${item.clock}`}
            onClick={() => onPlayAt(item.start_sec)}
          >
            {item.clock}
          </button>
        ) : (
          <span className="fd-copy-clock sys-mono">{item.clock}</span>
        )}
        <span className="fd-copy-tag">Clip copy</span>
        <span
          className={
            item.grounded
              ? "fd-copy-tag fd-copy-tag--ok"
              : "fd-copy-tag fd-copy-tag--warn"
          }
        >
          {item.grounded ? "Grounded" : "Needs check"}
        </span>
      </div>
      <p className="fd-copy-clip-title">{item.title}</p>
      <p className="fd-copy-text">{item.post}</p>
      <GroundingIssues issues={item.grounding_issues} />
      <div className="fd-copy-item-actions">
        <Button
          disabledReason={blocked}
          {...reason.describedBy}
          onClick={() => onAccept(item.id)}
        >
          Accept
        </Button>
        <Button
          disabledReason={busy ? "Updating proposal…" : undefined}
          onClick={() => onReject(item.id)}
        >
          Reject
        </Button>
      </div>
      {reason.note}
    </li>
  );
}

/**
 * Host review surface inside Show notes and feed for pending and accepted
 * transcript-grounded show-note bullets and approved-clip copy (#4459).
 */
export function GroundedCopyTray({ copy, onPlayAt, onCopyText }: Props) {
  const headingId = useId();
  const data = copy.data;
  if (!data) {
    if (copy.problem) {
      return (
        <div className="fd-problem" role="alert">
          <StatusRow
            density="alert"
            state="failed"
            title="Could not load proposed show notes"
            detail={copy.problem}
            action={{ label: "Try again", onAction: copy.refresh }}
          />
        </div>
      );
    }
    return null;
  }

  const showNotes = Array.isArray(data.show_notes) ? data.show_notes : [];
  const clipCopy = Array.isArray(data.clip_copy) ? data.clip_copy : [];
  const pendingNotes = showNotes.filter((n) => n.status === "pending");
  // Its words were cut or changed since, though other audio of its passage still plays.
  const outdatedNotes = showNotes.filter(
    (n) => n.status === "accepted" && !n.grounded && !n.removed,
  );
  const decidedNotes = showNotes.filter(
    (n) => n.status !== "pending" && !outdatedNotes.includes(n),
  );
  const pendingClips = clipCopy.filter((c) => c.status === "pending");
  const acceptedClips = clipCopy.filter((c) => c.status === "accepted");

  if (
    pendingNotes.length === 0 &&
    outdatedNotes.length === 0 &&
    decidedNotes.length === 0 &&
    pendingClips.length === 0 &&
    acceptedClips.length === 0
  ) {
    return null;
  }

  const groundedClipCountByTarget = new Map<string, number>();
  for (const clip of pendingClips) {
    if (!clip.grounded) continue;
    groundedClipCountByTarget.set(
      clip.clip_id,
      (groundedClipCountByTarget.get(clip.clip_id) ?? 0) + 1,
    );
  }
  const groundedPendingIds = [
    ...pendingNotes.filter((n) => n.grounded).map((n) => n.id),
    ...pendingClips
      .filter(
        (c) =>
          c.grounded && (groundedClipCountByTarget.get(c.clip_id) ?? 0) === 1,
      )
      .map((c) => c.id),
  ];
  const pendingTotal = pendingNotes.length + pendingClips.length;

  return (
    <section
      className="fd-copy"
      aria-labelledby={headingId}
      data-grounded-copy-tray
    >
      <div className="fd-copy-head">
        <div className="fd-copy-title-wrap">
          <h3 id={headingId} className="fd-copy-heading">
            Proposed show notes and clip copy
          </h3>
          <p className="fd-copy-summary">
            {pendingTotal > 0
              ? `${plural(pendingTotal, "proposal")} waiting for your review.`
              : outdatedNotes.length > 0
                ? `${plural(outdatedNotes.length, "accepted note")} to check.`
                : "All proposals reviewed."}
          </p>
        </div>
        <div className="fd-copy-head-actions">
          <Button
            disabledReason={copy.busy ? "Checking grounding…" : undefined}
            onClick={copy.recheck}
          >
            Check grounding
          </Button>
          {groundedPendingIds.length >= 2 ? (
            <Button
              disabledReason={copy.busy ? "Updating proposals…" : undefined}
              onClick={() => copy.accept(groundedPendingIds)}
            >
              Accept all grounded ({groundedPendingIds.length})
            </Button>
          ) : null}
        </div>
      </div>

      {copy.problem ? (
        <div className="fd-problem" role="alert">
          <StatusRow
            density="alert"
            state="failed"
            title="Could not update proposals"
            detail={copy.problem}
            action={{ label: "Dismiss", onAction: copy.dismissProblem }}
          />
        </div>
      ) : null}

      {data.notes_pinned && pendingNotes.length > 0 ? (
        <p className="fd-copy-pin-note">
          Your show notes are pinned. Accepting bullets saves them without
          overwriting your pinned text.
        </p>
      ) : null}

      {outdatedNotes.length > 0 ? (
        <div className="fd-copy-group">
          <h4 className="fd-copy-subheading">
            Accepted, but not in the transcript
          </h4>
          {data.notes_pinned ? (
            <p className="fd-copy-pin-note">
              Your show notes are pinned, so removing a note here leaves your
              pinned text as it is.
            </p>
          ) : null}
          <ul className="fd-copy-list">
            {outdatedNotes.map((item) => (
              <NoteProposalRow
                key={item.id}
                item={item}
                busy={copy.busy}
                onAccept={(id) => copy.accept([id])}
                onReject={(id) => copy.reject([id])}
                onPlayAt={onPlayAt}
              />
            ))}
          </ul>
        </div>
      ) : null}

      {pendingNotes.length > 0 ? (
        <div className="fd-copy-group">
          <h4 className="fd-copy-subheading">Show-note bullets</h4>
          <ul className="fd-copy-list">
            {pendingNotes.map((item) => (
              <NoteProposalRow
                key={item.id}
                item={item}
                busy={copy.busy}
                onAccept={(id) => copy.accept([id])}
                onReject={(id) => copy.reject([id])}
                onPlayAt={onPlayAt}
              />
            ))}
          </ul>
        </div>
      ) : null}

      {pendingClips.length > 0 ? (
        <div className="fd-copy-group">
          <h4 className="fd-copy-subheading">Approved-clip copy</h4>
          <ul className="fd-copy-list">
            {pendingClips.map((item) => (
              <ClipProposalRow
                key={item.id}
                item={item}
                busy={copy.busy}
                onAccept={(id) => copy.accept([id])}
                onReject={(id) => copy.reject([id])}
                onPlayAt={onPlayAt}
              />
            ))}
          </ul>
        </div>
      ) : null}

      {acceptedClips.length > 0 ? (
        <div className="fd-copy-group">
          <h4 className="fd-copy-subheading">Accepted clip copy</h4>
          <ul className="fd-copy-list">
            {acceptedClips.map((item) => (
              <li key={item.id} className="fd-copy-item fd-copy-item--accepted">
                <div className="fd-copy-item-head">
                  <span className="fd-copy-clock sys-mono">{item.clock}</span>
                  <span className="fd-copy-tag fd-copy-tag--ok">Accepted</span>
                  {item.grounded ? null : (
                    <span className="fd-copy-tag fd-copy-tag--warn">
                      Needs check
                    </span>
                  )}
                </div>
                <p className="fd-copy-clip-title">{item.title}</p>
                <p className="fd-copy-text">{item.post}</p>
                <GroundingIssues issues={item.grounding_issues} />
                <div className="fd-copy-item-actions">
                  <Button
                    onClick={() =>
                      onCopyText(`${item.title}\n\n${item.post}`, "clip copy")
                    }
                  >
                    Copy post
                  </Button>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {decidedNotes.length > 0 ? (
        <details className="fd-copy-reviewed">
          <summary>Reviewed show notes ({decidedNotes.length})</summary>
          <ul className="fd-copy-list">
            {decidedNotes.map((item) => (
              <li key={item.id} className="fd-copy-item fd-copy-item--reviewed">
                <div className="fd-copy-item-head">
                  <span className="fd-copy-clock sys-mono">{item.clock}</span>
                  {item.kind === "link_callout" ? (
                    <span className="fd-copy-tag fd-copy-tag--callout">
                      Link callout
                    </span>
                  ) : null}
                  <span className="fd-copy-tag">
                    {item.status === "accepted" ? "Accepted" : "Rejected"}
                  </span>
                  {item.removed ? (
                    <span className="fd-copy-tag fd-copy-tag--warn">
                      Passage cut
                    </span>
                  ) : null}
                </div>
                <p className="fd-copy-text">{item.text}</p>
              </li>
            ))}
          </ul>
        </details>
      ) : null}
    </section>
  );
}

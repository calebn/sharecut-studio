import type { WaitingReply } from "../../comments/waitingPosts";
import { waitingSlot } from "../../state/outboxStore";
import type { CommentCardData } from "../../system/CommentCard";
import type { TimelineComment } from "../../types/project";

const EPISODE_SLACK_SEC = 0.01;

/** A whole-episode note is stored as the full span, so it shows no time. */
function isEpisodeNote(c: TimelineComment, durationSec: number): boolean {
  return (
    !c.audio_removed &&
    c.timeline_start <= 0 &&
    c.timeline_end != null &&
    Number.isFinite(durationSec) &&
    c.timeline_end >= durationSec - EPISODE_SLACK_SEC
  );
}

export function commentCardOf(
  c: TimelineComment,
  resolved: boolean,
  durationSec: number,
  waitingReplies: readonly WaitingReply[] = [],
): CommentCardData {
  const rootMentions = c.time_mentions?.filter((m) => m.reply_id == null);
  return {
    id: c.id,
    author: c.author,
    at: isEpisodeNote(c, durationSec)
      ? undefined
      : { start: c.timeline_start, end: c.timeline_end ?? undefined },
    ...(c.audio_removed ? { audioRemoved: true } : {}),
    body: c.body,
    ...(rootMentions && rootMentions.length > 0
      ? { timeMentions: rootMentions }
      : {}),
    resolved,
    resolvedBy: c.resolved_by ?? undefined,
    replies: [
      ...c.replies.map(({ id, author, body }) => {
        const replyMentions = c.time_mentions?.filter((m) => m.reply_id === id);
        return {
          id,
          author,
          body,
          ...(replyMentions && replyMentions.length > 0
            ? { timeMentions: replyMentions }
            : {}),
        };
      }),
      ...waitingReplies.map(({ row, state }) => ({
        id: waitingSlot(row.id),
        author: row.author,
        body: row.body,
        pending:
          state === "sending" ? ("sending" as const) : ("queued" as const),
      })),
    ],
    actions: c.action_items.map((a) => ({
      id: a.id,
      text: a.text,
      done: a.done,
      doneBy: a.completed_by ?? undefined,
    })),
  };
}

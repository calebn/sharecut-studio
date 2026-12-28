import { useState } from "react";
import { seekTransport } from "../../commands/seek";
import { useCommentActions } from "../../comments";
import { useCommentPicture } from "../../panels/useCommentPicture";
import { canReply, canSetAction, commentRole } from "../../shareMode";
import { useUnsentText } from "../../state/unsentText";
import { useDaw } from "../../state/useDaw";
import { CommentCard } from "../../system/CommentCard";
import { InlineError } from "../../ui";
import { isGuestAudience } from "../../utils/can";
import { commentCardOf } from "../hosts/commentCardData";

/**
 * The thread of one selected comment on the shared comment card. Resolve
 * belongs to the Action bar, so the card offers only Reopen, and only to the
 * host. A share link sees Reply when its link allows replies and never Reopen.
 */
export function CommentThread({ commentId }: { commentId: string }) {
  const { project, guestMode, shareCapabilities, projectPath } = useDaw(
    (s) => ({
      project: s.project,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
      projectPath: s.projectPath,
    }),
  );
  const role = commentRole(projectPath, guestMode);
  const pictureAt = useCommentPicture();
  const [replyBody, setReplyBody] = useState("");
  useUnsentText("Your reply", replyBody);
  const { busy, error, resolve, typing, reply, toggleAction } =
    useCommentActions({ role });
  const comment = project?.comments?.find((c) => c.id === commentId);
  if (!project || !comment)
    return <p className="ui-field-hint">Comment not found</p>;
  const mayReply = canReply(projectPath, guestMode, shareCapabilities);
  const mayToggle = canSetAction(projectPath, shareCapabilities);
  return (
    <div className="comment-thread">
      <CommentCard
        comment={commentCardOf(
          comment,
          comment.resolved,
          project.timeline_duration_sec,
        )}
        pictureUrl={pictureAt(comment.timeline_start)}
        onSelect={() => void seekTransport(comment.timeline_start, null)}
        onSelectTime={(sec) => void seekTransport(sec, null)}
        onResolve={
          !isGuestAudience(role) && comment.resolved
            ? () => void resolve(comment, false)
            : undefined
        }
        onToggleAction={
          mayToggle
            ? (actionId, done) => void toggleAction(comment, actionId, done)
            : undefined
        }
        reply={
          mayReply
            ? {
                body: replyBody,
                onBodyChange: (next) => {
                  typing(comment, replyBody);
                  setReplyBody(next);
                },
                onSubmit: () =>
                  void reply(comment, replyBody).then((ok) => {
                    if (ok) setReplyBody("");
                  }),
                state: busy ? "posting" : "idle",
              }
            : undefined
        }
      />
      <InlineError message={error} />
    </div>
  );
}

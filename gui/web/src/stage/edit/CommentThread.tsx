import { useRef } from "react";
import { seekTransport } from "../../commands/seek";
import { useCommentActions } from "../../comments";
import { useCommentPicture } from "../../panels/useCommentPicture";
import { canReply, canSetAction, commentRole } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { useItemDrafts } from "../../state/unsentText";
import { useDaw } from "../../state/useDaw";
import { CommentCard } from "../../system/CommentCard";
import { useFocusRescue } from "../../system/useFocusRescue";
import { InlineError } from "../../ui";
import { isGuestAudience } from "../../utils/can";
import { toastCopy } from "../../utils/toastCatalog";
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
  const drafts = useItemDrafts("Your reply");
  const replyBody = drafts.textOf(commentId);
  const { busy, error, resolve, typing, reply, toggleAction } =
    useCommentActions({ role });
  const threadRef = useRef<HTMLDivElement>(null);
  // Reopen goes with the press: the comment itself, as a field would open a phone's keyboard.
  useFocusRescue(
    threadRef,
    () => () =>
      threadRef.current?.querySelector<HTMLElement>(".sys-comment-main"),
  );
  const comment = project?.comments?.find((c) => c.id === commentId);
  if (!project || !comment)
    return <p className="ui-field-hint">Comment not found</p>;
  const mayReply = canReply(projectPath, guestMode, shareCapabilities);
  const mayToggle = canSetAction(projectPath, shareCapabilities);
  return (
    <div ref={threadRef} className="comment-thread">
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
            ? () =>
                void resolve(comment, false).then((ok) => {
                  if (ok) {
                    useDawStore
                      .getState()
                      .announceStatus(toastCopy("edit.commentReopened"));
                  }
                })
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
                  drafts.setText(commentId, next);
                },
                onSubmit: () =>
                  void reply(comment, replyBody).then((ok) => {
                    if (ok) drafts.sent(commentId, replyBody);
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

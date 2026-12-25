import { tip } from "../ui/tip";
import { SystemIcon } from "./SystemIcon";

/** The dock's Comment button. Until the project loads it is aria-disabled and described by the status line. */
export function DockComment({
  time,
  unavailable,
  statusId,
  onComment,
}: {
  time: string;
  unavailable?: boolean;
  statusId?: string;
  onComment: () => void;
}) {
  return (
    <button
      type="button"
      className="sys-listen-dock-comment"
      aria-label={`Comment at ${time}`}
      onClick={unavailable ? undefined : onComment}
      aria-disabled={unavailable || undefined}
      {...tip(
        { text: `Comment at ${time}`, drawnOnly: true },
        { "aria-describedby": unavailable ? statusId : undefined },
      )}
    >
      <SystemIcon name="message-square" size={16} />
      <span className="sys-listen-dock-comment-label">Comment</span>
    </button>
  );
}

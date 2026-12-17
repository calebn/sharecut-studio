import { Fragment } from "react";
import { splitCommentText } from "../comments/commentTimeMentions";
import type { CommentTimeMention } from "../types/project";
import { formatTimeShort } from "../utils/time";
import { SystemIcon } from "./SystemIcon";

export type CommentTextProps = {
  text: string;
  mentions?: readonly CommentTimeMention[];
  onSelectTime?: (sec: number) => void;
};

/** Render comment or reply text with source-anchored live time chips. */
export function CommentText({
  text,
  mentions,
  onSelectTime,
}: CommentTextProps) {
  const parts = splitCommentText(text, mentions);
  return (
    <>
      {parts.map((part, index) => {
        if (part.kind === "text") {
          return <Fragment key={`t-${index}`}>{part.text}</Fragment>;
        }
        const m = part.mention;
        const label = formatTimeShort(m.timeline_sec);
        const removed = Boolean(m.audio_removed);
        const content = (
          <>
            <SystemIcon name="play" size={12} />
            <span className="sys-mono sys-comment-time-chip-label">
              {label}
            </span>
            {removed ? (
              <span className="sys-comment-time-chip-removed">
                Audio removed
              </span>
            ) : null}
          </>
        );
        if (!onSelectTime) {
          return (
            <span
              key={`m-${m.char_start}-${m.char_end}`}
              className="sys-comment-time-chip"
              data-audio-removed={removed || undefined}
            >
              {content}
            </span>
          );
        }
        return (
          <button
            key={`m-${m.char_start}-${m.char_end}`}
            type="button"
            className="sys-comment-time-chip"
            data-audio-removed={removed || undefined}
            aria-label={
              removed ? `Jump to ${label}, Audio removed` : `Jump to ${label}`
            }
            onClick={(event) => {
              event.stopPropagation();
              onSelectTime(m.timeline_sec);
            }}
          >
            {content}
          </button>
        );
      })}
    </>
  );
}

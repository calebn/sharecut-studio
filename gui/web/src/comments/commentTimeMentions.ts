import type { CommentTimeMention } from "../types/project";

export type CommentTextPart =
  | { kind: "text"; text: string }
  | { kind: "mention"; mention: CommentTimeMention };

function isVerifiedMention(text: string, mention: CommentTimeMention): boolean {
  return (
    Number.isInteger(mention.char_start) &&
    Number.isInteger(mention.char_end) &&
    mention.char_start >= 0 &&
    mention.char_end > mention.char_start &&
    mention.char_end <= text.length &&
    text.slice(mention.char_start, mention.char_end) ===
      mention.original_text &&
    Number.isFinite(mention.timeline_sec) &&
    mention.timeline_sec >= 0
  );
}

/**
 * Split comment or reply text into plain spans and verified, sorted,
 * non-overlapping ``CommentTimeMention`` parts.
 */
export function splitCommentText(
  text: string,
  mentions?: readonly CommentTimeMention[],
): CommentTextPart[] {
  if (!text) return [];
  const valid = (mentions ?? [])
    .filter((mention) => isVerifiedMention(text, mention))
    .sort((a, b) => a.char_start - b.char_start || a.char_end - b.char_end);
  if (valid.length === 0) return [{ kind: "text", text }];

  const parts: CommentTextPart[] = [];
  let cursor = 0;
  for (const mention of valid) {
    if (mention.char_start < cursor) continue;
    if (mention.char_start > cursor) {
      parts.push({
        kind: "text",
        text: text.slice(cursor, mention.char_start),
      });
    }
    parts.push({ kind: "mention", mention });
    cursor = mention.char_end;
  }
  if (cursor < text.length) {
    parts.push({ kind: "text", text: text.slice(cursor) });
  }
  return parts;
}

export function hasVerifiedTimeMentions(
  text: string,
  mentions?: readonly CommentTimeMention[],
): boolean {
  return (mentions ?? []).some((mention) => isVerifiedMention(text, mention));
}

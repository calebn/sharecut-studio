import type { CommentTimeMention } from "../types/project";

export type CommentTextPart =
  | { kind: "text"; text: string }
  | { kind: "mention"; mention: CommentTimeMention };

type Place = { mention: CommentTimeMention; start: number; end: number };

/** Where each mention that still fits `text` stands in it, in order. */
function placesOf(
  text: string,
  mentions: readonly CommentTimeMention[] = [],
): Place[] {
  if (mentions.length === 0) return [];
  // The host counts characters, and this string counts an emoji as two or more.
  const at = [0];
  for (const char of text) at.push(at[at.length - 1]! + char.length);
  return mentions
    .flatMap((mention): Place[] => {
      const start = at[mention.char_start];
      const end = at[mention.char_end];
      return start !== undefined &&
        end !== undefined &&
        end > start &&
        text.slice(start, end) === mention.original_text &&
        Number.isFinite(mention.timeline_sec) &&
        mention.timeline_sec >= 0
        ? [{ mention, start, end }]
        : [];
    })
    .sort((a, b) => a.start - b.start || a.end - b.end);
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
  const places = placesOf(text, mentions);
  if (places.length === 0) return [{ kind: "text", text }];

  const parts: CommentTextPart[] = [];
  let cursor = 0;
  for (const { mention, start, end } of places) {
    if (start < cursor) continue;
    if (start > cursor) {
      parts.push({ kind: "text", text: text.slice(cursor, start) });
    }
    parts.push({ kind: "mention", mention });
    cursor = end;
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
  return placesOf(text, mentions).length > 0;
}

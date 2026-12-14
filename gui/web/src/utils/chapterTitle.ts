const EDGE_SPACE = /^[\s\p{Cc}\p{Cf}]+|[\s\p{Cc}\p{Cf}]+$/gu;

/** Trim leading and trailing whitespace, controls, and invisible format characters. */
export function chapterTitle(text: string): string {
  return text.replace(EDGE_SPACE, "");
}

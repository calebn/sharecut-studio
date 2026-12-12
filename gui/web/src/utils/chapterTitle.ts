const EDGE_SPACE = /^[\s\u001c-\u001f\u0085]+|[\s\u001c-\u001f\u0085]+$/g;

export function chapterTitle(text: string): string {
  return text.replace(EDGE_SPACE, "");
}

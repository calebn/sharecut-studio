const PY_EDGE_SPACE =
  /^[\t-\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+|[\t-\r\x1c-\x1f \x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+$/gu;

/** Python's `str.strip()`: it drops U+001C-001F and U+0085 and keeps U+FEFF, the reverse of `trim`. */
export function pyStrip(text: string): string {
  return text.replace(PY_EDGE_SPACE, "");
}

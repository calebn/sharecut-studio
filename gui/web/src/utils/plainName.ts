/** What breaks a line or has no place in a saved name, with the blanks around it. */
const NOT_IN_A_NAME = /\s*[\p{Cc}\u2028\u2029\ufffe\uffff]+\s*/gu;

/** A name on one line and trimmed, as the host saves it (`plain_name` in `util/text.py`). */
export function plainName(name: string): string {
  return name.replace(NOT_IN_A_NAME, " ").trim();
}

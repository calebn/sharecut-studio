const FULL_WIDTH = /[\uff01-\uff5e]/g;
const FULL_WIDTH_OFFSET = 0xfee0;
const LONE_COMMA = /^[^.,]*,[^.,]*$/;
const GROUPS_THOUSANDS = /,\d{3}(?!\d)/;

/**
 * Typed text the way the number and time parsers read it: full-width characters and the minus
 * sign as ASCII, and a decimal comma as a point. A comma that may mean something else stays, so
 * the parser refuses the text. "1,500" is refused but in seconds ("s"), which nobody groups.
 */
export function plainNumberText(text: string, unit?: string): string {
  const ascii = text
    .replace(FULL_WIDTH, (char) =>
      String.fromCharCode(char.charCodeAt(0) - FULL_WIDTH_OFFSET),
    )
    .replaceAll("\u2212", "-")
    .trim();
  const decimal =
    LONE_COMMA.test(ascii) && (unit === "s" || !GROUPS_THOUSANDS.test(ascii));
  return decimal ? ascii.replace(",", ".") : ascii;
}

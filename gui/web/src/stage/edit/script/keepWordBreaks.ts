import { spaceBetween } from "../../../utils/wordSpacing";

/** Whether a word can end after `before` when `after` follows it in the same text. */
const breaksHere = (before: string, after: string) =>
  before === "" ||
  after === "" ||
  /\s$/.test(before) ||
  /^\s/.test(after) ||
  spaceBetween(before, after) === "";

/**
 * `typed`, the new text for `words`, with a space again between the words that
 * did not change. The field shows Chinese and Thai words without spaces and the
 * server takes each spaced part as a word, so one corrected letter would
 * otherwise make one long word of them all. A text with spaces stays as typed.
 */
export function keepWordBreaks(
  words: readonly string[],
  typed: string,
): string {
  const spaceAfter = (at: number) =>
    at < 0 || at >= words.length - 1
      ? ""
      : spaceBetween(words[at] ?? "", words[at + 1] ?? "");

  let heads = 0;
  let start = 0;
  for (let at = 0, end = 0; at < words.length; at++) {
    const next = spaceAfter(at - 1) + (words[at] ?? "");
    if (!typed.startsWith(next, end)) break;
    end += next.length;
    if (breaksHere(typed.slice(0, end), typed.slice(end))) {
      heads = at + 1;
      start = end;
    }
  }
  let tails = 0;
  let stop = typed.length;
  for (let at = words.length - 1, end = stop; at >= heads; at--) {
    const next = (words[at] ?? "") + spaceAfter(at);
    if (!typed.slice(start, end).endsWith(next)) break;
    end -= next.length;
    if (breaksHere(typed.slice(0, end), typed.slice(end))) {
      tails = words.length - at;
      stop = end;
    }
  }

  const before = words.slice(0, heads);
  const after = words.slice(words.length - tails);
  const changed = typed.slice(start, stop);
  // Every word is still there, so what was added belongs to the word it touches.
  const grown = heads + tails === words.length && changed !== "";
  if (grown && heads > 0 && !/^\s/.test(changed)) {
    before.push(`${before.pop() ?? ""}${changed}`);
  } else if (grown && tails > 0 && !/\s$/.test(changed)) {
    after.unshift(`${changed}${after.shift() ?? ""}`);
  } else {
    before.push(changed);
  }
  return [...before, ...after]
    .map((part) => part.trim())
    .filter((part) => part !== "")
    .join(" ");
}

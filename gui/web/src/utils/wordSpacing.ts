/**
 * Where words have a space between them. Chinese, Japanese, Thai, Lao, Khmer
 * and Burmese have none. Korean letters are as wide, but Korean has spaces.
 * The same letters as `util/word_spacing.py`.
 */
const UNSPACED_LETTER = String.raw`[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u2e80-\u2fdf\u3001-\u312f\u3190-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff01-\uff60\u{20000}-\u{3ffff}]`;

const HOLDS_UNSPACED = new RegExp(UNSPACED_LETTER, "u");
const STARTS_UNSPACED = new RegExp(`^${UNSPACED_LETTER}`, "u");
const ENDS_UNSPACED = new RegExp(`${UNSPACED_LETTER}$`, "u");

/** A word that ends a sentence, with any closing quotes and brackets after the mark. */
export const SENTENCE_END = /[.!?…。．！？｡؟۔।॥။។]["'”’)\]}»」』）】》〉]*$/u;

/** Whether `text` holds a letter of a language that has no spaces between words. */
export const isUnspaced = (text: string): boolean => HOLDS_UNSPACED.test(text);

/** `text` without its spaces and punctuation. */
export const lettersOnly = (text: string): string =>
  text.replace(/[\p{P}\s]+/gu, "");

/** What stands between two words. */
export function spaceBetween(before: string, after: string): "" | " " {
  if (!STARTS_UNSPACED.test(after) || !ENDS_UNSPACED.test(before)) return " ";
  if (!/\p{P}$/u.test(before) || !/^\p{P}/u.test(after)) return "";
  // Two marks: Korean and English put a title in 《》 too, and have a space
  // between two.
  const letters = lettersOnly(before + after);
  return letters === "" || isUnspaced(letters) ? "" : " ";
}

/** Words as a person reads them. */
export function joinWords(texts: readonly string[]): string {
  let joined = "";
  texts.forEach((text, at) => {
    joined += at === 0 ? text : spaceBetween(texts[at - 1] ?? "", text) + text;
  });
  return joined;
}

/** `joinWords` for words that were joined with a space each, as the server compares them. */
export const closeSpaces = (spaced: string): string =>
  joinWords(spaced.split(" "));

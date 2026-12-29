import { joinWords, spaceBetween } from "../utils/wordSpacing";
import type { UnsureContext } from "./ReviewQueue";

/** An unsure word with the words around it, spaced as their language is written. */
export function UnsureExcerpt({ before, focus, after }: UnsureContext) {
  return (
    <>
      {before.length
        ? joinWords(before) + spaceBetween(before.at(-1) ?? "", focus)
        : null}
      <strong className="sys-sugg-unsure">{focus}</strong>
      {after.length
        ? spaceBetween(focus, after[0] ?? "") + joinWords(after)
        : null}
    </>
  );
}

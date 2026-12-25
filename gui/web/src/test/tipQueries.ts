import {
  buildQueries,
  type Matcher,
  type MatcherOptions,
  queryAllByAttribute,
} from "@testing-library/react";

/** `getByTitle` for the drawn tip: elements whose bubble would say `text`. */
function queryAllByTip(
  container: HTMLElement,
  text: Matcher,
  options?: MatcherOptions,
) {
  return queryAllByAttribute("data-tip", container, text, options);
}

export const [queryByTip, , getByTip, , findByTip] = buildQueries(
  queryAllByTip,
  (_, text) => `Found more than one element with the tip: ${String(text)}`,
  (_, text) => `Found no element with the tip: ${String(text)}`,
);

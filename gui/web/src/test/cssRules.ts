import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));

export function partial(name: string): string {
  return readFileSync(join(here, "../styles/partials", name), "utf8");
}

/** A selector list, trimmed, whitespace-collapsed and sorted, for comparison. */
export function selectorList(list: string): string {
  return list
    .split(",")
    .map((s) => s.trim().replace(/\s+/g, " "))
    .sort()
    .join(",");
}

const RULE_RE = /(?:^|\n)([^\s{}@][^{}]*?)\{([^}]*)\}/g;

/** Every top-level rule as [selectorList, body] (same regex as `rule`). */
export function rules(css: string): [string, string][] {
  const bare = css.replace(/\/\*[\s\S]*?\*\//g, "");
  return [...bare.matchAll(RULE_RE)].map((m) => [
    (m[1] ?? "").trim().replace(/\s+/g, " "),
    m[2] ?? "",
  ]);
}

/**
 * The body of the first top-level rule whose selector list equals `selector`,
 * ignoring selector order, spacing and comments.
 */
export function rule(css: string, selector: string): string {
  const want = selectorList(selector);
  for (const [sel, body] of rules(css)) {
    if (body && selectorList(sel) === want) {
      return body;
    }
  }
  throw new Error(`No ${selector} rule`);
}

/** Every rule, including those nested in @media and @container, with `:is()` lists expanded. */
export type CssRule = { context: string; selectors: string[]; body: string };

function splitTop(list: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let from = 0;
  for (let k = 0; k < list.length; k++) {
    if (list[k] === "(") depth++;
    else if (list[k] === ")") depth--;
    else if (list[k] === "," && depth === 0) {
      parts.push(list.slice(from, k));
      from = k + 1;
    }
  }
  parts.push(list.slice(from));
  return parts.map((x) => x.trim()).filter(Boolean);
}

function expandIs(selector: string): string[] {
  const at = selector.indexOf(":is(");
  if (at < 0) return [selector];
  let depth = 0;
  let end = at + 3;
  for (; end < selector.length; end++) {
    if (selector[end] === "(") depth++;
    else if (selector[end] === ")" && --depth === 0) break;
  }
  const inner = selector.slice(at + 4, end);
  return splitTop(inner).flatMap((alt) =>
    expandIs(
      `${selector.slice(0, at)}${alt}${selector.slice(end + 1)}`.replace(
        /\s+/g,
        " ",
      ),
    ),
  );
}

export function cssRules(css: string, context = ""): CssRule[] {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const out: CssRule[] = [];
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf("{", i);
    if (open < 0) break;
    let depth = 1;
    let j = open + 1;
    while (j < text.length && depth > 0) {
      if (text[j] === "{") depth++;
      else if (text[j] === "}") depth--;
      j++;
    }
    const head = text.slice(i, open).trim().replace(/\s+/g, " ");
    const body = text.slice(open + 1, j - 1);
    if (head.startsWith("@")) {
      const nested = head.startsWith("@container") || head.startsWith("@media");
      if (nested) out.push(...cssRules(body, head));
    } else {
      out.push({
        context,
        selectors: splitTop(head).flatMap(expandIs),
        body: body.replace(/\s+/g, " "),
      });
    }
    i = j;
  }
  return out;
}

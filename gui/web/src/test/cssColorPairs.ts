import { at } from "./at";
import { SRC_ROOT, sourceFiles } from "./sourceFiles";
import { type ThemeName, themeTokens } from "./themeTokens";

/** One style rule that paints both its text colour and its background. */
export type ColorRule = {
  file: string;
  selector: string;
  color: string;
  background: string;
};

type Rgba = readonly [number, number, number, number];

type CssRule = {
  file: string;
  /** Enclosing at-rules and selectors, outermost first. */
  path: readonly string[];
  declarations: readonly (readonly [string, string])[];
};

function* cssRules(): Generator<CssRule> {
  for (const { rel, text } of sourceFiles(SRC_ROOT, /\.css$/)) {
    // The theme layer defines the tokens; Storybook chrome is not the app.
    if (rel.startsWith("storybook/") || rel.startsWith("styles/theme")) {
      continue;
    }
    const open: { prelude: string; decls: [string, string][] }[] = [];
    let buffer = "";
    const declare = () => {
      const colon = buffer.indexOf(":");
      const top = open.at(-1);
      if (top && colon > 0) {
        top.decls.push([
          buffer.slice(0, colon).trim(),
          buffer
            .slice(colon + 1)
            .replace(/\s+/g, " ")
            .trim(),
        ]);
      }
      buffer = "";
    };
    for (const char of text.replace(/\/\*[\s\S]*?\*\//g, "")) {
      if (char === "{") {
        open.push({ prelude: buffer.replace(/\s+/g, " ").trim(), decls: [] });
        buffer = "";
      } else if (char === "}") {
        declare();
        const path = open.map((block) => block.prelude);
        const block = open.pop();
        yield { file: rel, path, declarations: block?.decls ?? [] };
      } else if (char === ";") {
        declare();
      } else {
        buffer += char;
      }
    }
  }
}

const RULES = [...cssRules()].filter(
  (rule) => !rule.path.some((p) => p.includes("forced-colors: active")),
);

/** Every value any rule gives a component's own custom property. */
const LOCALS = new Map<string, Set<string>>();
for (const { declarations } of RULES) {
  for (const [name, value] of declarations) {
    if (name.startsWith("--")) {
      LOCALS.set(name, (LOCALS.get(name) ?? new Set()).add(value));
    }
  }
}

const DISABLED =
  /:disabled|\[disabled|\[aria-disabled="true"\]|\[data-disabled/;

/** Component properties that only script sets, and what it can set them to. */
const PRESENCE = Array.from(
  { length: 8 },
  (_, index) => `var(--color-presence-${index})`,
);
const SCRIPT_SET: Readonly<Record<string, readonly string[]>> = {
  "--avatar-color": PRESENCE,
  "--presence-color": PRESENCE,
  "--sys-clip-color": PRESENCE,
  "--sys-person-color": PRESENCE,
  "--sys-presence-color": PRESENCE,
  "--track-identity-color": [
    "var(--color-clip-dialogue-0)",
    "var(--color-clip-dialogue-1)",
    "var(--color-clip-dialogue-2)",
    "var(--color-clip-music)",
    "var(--color-clip-sfx)",
  ],
};

/** Selectors of a list that are not a disabled state (WCAG 1.4.3 exempts those). */
function enabledSelector(selector: string): boolean {
  let rest = selector;
  // Drop `:not(...)` first: excluding disabled controls is not selecting them.
  for (let last = ""; last !== rest; ) {
    last = rest;
    rest = rest.replace(/:(not|where)\([^()]*\)/g, "");
  }
  return rest.split(",").some((part) => !DISABLED.test(part));
}

const NO_PAINT = /^(transparent|none|inherit|currentcolor|unset|initial)$/i;

export function rulesPaintingTextAndGround(): ColorRule[] {
  const found: ColorRule[] = [];
  for (const { file, path, declarations } of RULES) {
    const last = (...names: string[]) =>
      declarations.filter(([name]) => names.includes(name)).at(-1)?.[1];
    const color = last("color")?.replace(/ !important$/, "");
    const background = last("background", "background-color")?.replace(
      / !important$/,
      "",
    );
    const selector = path.at(-1) ?? "";
    if (
      color &&
      background &&
      !NO_PAINT.test(color) &&
      !NO_PAINT.test(background) &&
      enabledSelector(selector)
    ) {
      found.push({ file, selector, color, background });
    }
  }
  return found;
}

/** `a, b, c` split at the top level only. */
function parts(list: string): string[] {
  const out: string[] = [];
  let depth = 0;
  let from = 0;
  for (let i = 0; i < list.length; i++) {
    if (list[i] === "(") depth++;
    else if (list[i] === ")") depth--;
    else if (list[i] === "," && depth === 0) {
      out.push(list.slice(from, i).trim());
      from = i + 1;
    }
  }
  out.push(list.slice(from).trim());
  return out;
}

function hexColor(hex: string): Rgba {
  const digits = hex.slice(1);
  const full = digits.length === 3 ? digits.replace(/./g, "$&$&") : digits;
  const channel = (i: number) => Number.parseInt(full.slice(i, i + 2), 16);
  return [
    channel(0),
    channel(2),
    channel(4),
    full.length === 8 ? channel(6) / 255 : 1,
  ];
}

/** `color-mix(in srgb, …)` with premultiplied alpha, as the browser mixes. */
function mix(a: Rgba, p: number, b: Rgba, q: number): Rgba {
  const alpha = a[3] * p + b[3] * q;
  const channel = (i: 0 | 1 | 2) =>
    alpha === 0 ? 0 : (a[i] * a[3] * p + b[i] * b[3] * q) / alpha;
  return [channel(0), channel(1), channel(2), alpha];
}

const THEME_TOKENS = new Map<ThemeName, Map<string, string>>();

function tokensOf(theme: ThemeName): Map<string, string> {
  const cached = THEME_TOKENS.get(theme);
  if (cached) return cached;
  const tokens = themeTokens(theme);
  THEME_TOKENS.set(theme, tokens);
  return tokens;
}

/**
 * Every colour a CSS value can paint in a theme: each gradient stop, and each
 * value a component property is given anywhere. A property set only from script
 * falls back to the value's own fallback.
 */
export function paints(
  value: string,
  theme: ThemeName,
  seen: ReadonlySet<string> = new Set(),
): Rgba[] {
  const text = value.trim();
  if (text === "transparent") return [[0, 0, 0, 0]];
  if (text === "white") return [[255, 255, 255, 1]];
  if (text === "black") return [[0, 0, 0, 1]];
  if (/^#[0-9a-f]+$/i.test(text)) return [hexColor(text)];
  const call = text.match(/^([\w-]+)\(([\s\S]*)\)$/);
  if (!call) throw new Error(`Cannot read the colour "${value}"`);
  const [name, args] = [at(call, 1), parts(at(call, 2))];
  if (name === "var") {
    const property = at(args, 0);
    const token = tokensOf(theme).get(property);
    if (token != null) return paints(token, theme, seen);
    const local = seen.has(property)
      ? undefined
      : (SCRIPT_SET[property] ?? LOCALS.get(property));
    const next = new Set(seen).add(property);
    if (local) return [...local].flatMap((v) => paints(v, theme, next));
    if (args.length > 1) return paints(args.slice(1).join(","), theme, seen);
    throw new Error(`Unresolved property ${property}`);
  }
  if (name === "color-mix") {
    const stop = (arg: string) => {
      const share = arg.match(/^([\s\S]*?)\s+([\d.]+)%$/);
      return share
        ? { color: at(share, 1), share: Number(at(share, 2)) / 100 }
        : { color: arg, share: undefined };
    };
    const a = stop(at(args, 1));
    const b = stop(at(args, 2));
    const p = a.share ?? 1 - (b.share ?? 0.5);
    const q = b.share ?? 1 - p;
    return paints(a.color, theme, seen).flatMap((x) =>
      paints(b.color, theme, seen).map((y) => mix(x, p, y, q)),
    );
  }
  if (name.endsWith("-gradient")) {
    return args
      .map((arg) => arg.replace(/(\s+-?[\d.]+(%|rem|px|em)?){1,2}$/, "").trim())
      .filter((arg) =>
        /^(#|var\(|color-mix\(|transparent|white|black)/.test(arg),
      )
      .flatMap((arg) => paints(arg, theme, seen));
  }
  throw new Error(`Cannot read the colour "${value}"`);
}

/** Surfaces a translucent fill can land on. */
const GROUNDS = [
  "--color-field",
  "--color-bg-canvas",
  "--color-bg-base",
  "--color-bg-raised",
  "--color-bg-overlay",
  "--color-bg-sunken",
] as const;

/** `top` over an opaque `bottom`, in sRGB like the browser. */
function over(top: Rgba, bottom: Rgba): Rgba {
  const channel = (i: 0 | 1 | 2) =>
    Math.round(top[i] * top[3] + bottom[i] * (1 - top[3]));
  return [channel(0), channel(1), channel(2), 1];
}

function hex(color: Rgba): string {
  return `#${color
    .slice(0, 3)
    .map((v) => Math.round(v).toString(16).padStart(2, "0"))
    .join("")}`;
}

/**
 * The ink and ground pairs a text/background declaration paints in a theme, as
 * opaque hex. A translucent ground is laid over each of `surfaces` in turn.
 */
export function paintedPairs(
  color: string,
  background: string,
  theme: ThemeName,
  surfaces: readonly string[] = GROUNDS,
): { ink: string; ground: string }[] {
  const inks = paints(color, theme);
  const grounds = paints(background, theme).flatMap((fill) =>
    fill[3] === 1
      ? [fill]
      : surfaces.flatMap((name) =>
          paints(`var(${name})`, theme).map((under) => over(fill, under)),
        ),
  );
  return grounds.flatMap((ground) =>
    inks.map((ink) => ({ ink: hex(over(ink, ground)), ground: hex(ground) })),
  );
}

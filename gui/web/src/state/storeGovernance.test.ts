import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import {
  SRC_ROOT,
  sourceFiles,
  srcRelative,
  walkTsFiles,
} from "../test/sourceFiles";

/**
 * Whole-store reads: `useDaw()` / `useDawStore()` with no selector, or with an
 * inline arrow identity selector such as `(s) => s`, `(s: DawState) => s`,
 * `(s) => { return s; }`, optionally wrapped in `useShallow(...)` or followed
 * by extra arguments (`(s) => s, shallow`). All subscribe to every store
 * change. A named identity function (`useDaw(identity)`) is not detected.
 */
const WHOLE_STORE_READ =
  /\buseDaw(?:Store)?\(\s*(?:(?:useShallow\(\s*)?\(?\s*(\w+)(?:\s*:\s*[\w.<>[\]]+)?\s*\)?\s*=>\s*(?:\1|\{\s*return\s+\1\s*;?\s*\})\s*\)?\s*(?:,[^)]*)?)?\)/g;

function wholeStoreReads(text: string): number {
  return text.match(WHOLE_STORE_READ)?.length ?? 0;
}

/**
 * Hot fields change every frame (playhead, scroll) or every presence frame.
 * Only leaves select them; handlers read `useDawStore.getState()`.
 */
const HOT_FIELDS = [
  "playheadSec",
  "scrollLeft",
  "sessionClients",
  "pointerTrackId",
  "splitHoverSec",
] as const;
const HOT_FIELD_SET: ReadonlySet<string> = new Set(HOT_FIELDS);
const HOT_FIELD_ALTERNATION = HOT_FIELDS.join("|");

/** `s.<hot field>` anywhere: the repo's selector parameter convention. */
const HOT_FIELD_READ = new RegExp(`\\bs\\.(${HOT_FIELD_ALTERNATION})\\b`, "g");

/** A hot field's bare name, for a destructuring selector parameter. */
const HOT_FIELD_NAME = new RegExp(`\\b(${HOT_FIELD_ALTERNATION})\\b`, "g");

/**
 * Where an inline selector starts: just past `useDaw(`, `useDawStore(` or
 * `useShallow(` (also `useDawStore(useShallow(`). `selectorAt` parses the
 * function (if any) from there.
 */
const SELECTOR_CALL =
  /\b(?:useDaw(?:Store)?|useShallow)\(\s*(?:useShallow\(\s*)?/g;

/**
 * Where a hoisted selector starts: an arrow or `function` whose first
 * parameter is annotated with a type naming `DawState`, e.g.
 * `(st: DawState) =>` or `function pick(st: Pick<DawState, "scrollLeft">)`.
 */
const TYPED_SELECTOR =
  /(?:\bfunction\b\s*\w*\s*)?\(\s*(?:\w+|\{[^)]*?\})\s*:[^)]*\bDawState\b/g;

/** Index of the first non-whitespace character at or after `from`. */
function skipSpace(text: string, from: number): number {
  return from + (/^\s*/.exec(text.slice(from))?.[0].length ?? 0);
}

/**
 * Index just past a string literal, template literal or comment starting at
 * `i`, or `i` itself when none starts there, so the bracket scans below never
 * count a bracket inside one. A template's `${...}` holes are skipped with
 * `closeOf`, so a literal nested in a hole is skipped too. Regex literals are
 * not recognised.
 */
function skipLiteral(text: string, i: number): number {
  const ch = text[i];
  if (ch === '"' || ch === "'") {
    let j = i + 1;
    while (j < text.length && text[j] !== ch && text[j] !== "\n") {
      j += text[j] === "\\" ? 2 : 1;
    }
    return Math.min(j + 1, text.length);
  }
  if (ch === "`") {
    let j = i + 1;
    while (j < text.length && text[j] !== "`") {
      if (text[j] === "\\") {
        j += 2;
      } else if (text.startsWith("${", j)) {
        j = closeOf(text, j + 2, "{", "}");
      } else {
        j += 1;
      }
    }
    return Math.min(j + 1, text.length);
  }
  if (text.startsWith("//", i)) {
    const eol = text.indexOf("\n", i);
    return eol === -1 ? text.length : eol + 1;
  }
  if (text.startsWith("/*", i)) {
    const end = text.indexOf("*/", i + 2);
    return end === -1 ? text.length : end + 2;
  }
  return i;
}

/** Index just past the `close` matching an `open` already open before `from`. */
function closeOf(
  text: string,
  from: number,
  open: string,
  close: string,
): number {
  let depth = 1;
  let i = from;
  while (i < text.length) {
    const skipped = skipLiteral(text, i);
    if (skipped !== i) {
      i = skipped;
      continue;
    }
    if (text[i] === open) {
      depth += 1;
    } else if (text[i] === close) {
      depth -= 1;
      if (depth === 0) {
        return i + 1;
      }
    }
    i += 1;
  }
  return text.length;
}

type PickDawCall = { keys: string[]; literal: boolean };

function pickDawCalls(text: string): PickDawCall[] {
  const calls: PickDawCall[] = [];
  let i = 0;
  while (i < text.length) {
    const skipped = skipLiteral(text, i);
    if (skipped !== i) {
      i = skipped;
      continue;
    }
    if (
      !text.startsWith("pickDaw", i) ||
      /[\w$]/.test(text[i - 1] ?? "") ||
      /[\w$]/.test(text[i + "pickDaw".length] ?? "")
    ) {
      i += 1;
      continue;
    }
    if (/\bfunction\s*$/.test(text.slice(0, i))) {
      i += "pickDaw".length;
      continue;
    }
    let open = skipSpace(text, i + "pickDaw".length);
    if (text[open] === "<") {
      open = skipSpace(text, closeOf(text, open + 1, "<", ">"));
    }
    if (text[open] !== "(") {
      i += "pickDaw".length;
      continue;
    }
    const close = closeOf(text, open + 1, "(", ")") - 1;
    const args: string[] = [];
    let start = open + 1;
    let depth = 0;
    for (let j = start; j < close; j += 1) {
      const argumentLiteralEnd = skipLiteral(text, j);
      if (argumentLiteralEnd !== j) {
        j = argumentLiteralEnd - 1;
        continue;
      }
      const ch = text.charAt(j);
      if ("([{<".includes(ch)) {
        depth += 1;
      } else if (")]}>".includes(ch)) {
        depth -= 1;
      } else if (ch === "," && depth === 0) {
        args.push(text.slice(start, j).trim());
        start = j + 1;
      }
    }
    if (text.slice(start, close).trim() !== "") {
      args.push(text.slice(start, close).trim());
    }
    const keys: string[] = [];
    let literal = true;
    for (const arg of args) {
      const match = /^(?:"([^"\\]*)"|'([^'\\]*)')$/.exec(arg);
      if (match === null) {
        literal = false;
      } else {
        const key = match[1] ?? match[2];
        if (key !== undefined) keys.push(key);
      }
    }
    calls.push({ keys, literal });
    i = close + 1;
  }
  return calls;
}

function nonLiteralPickDawCalls(
  files: Iterable<{ rel: string; text: string }>,
): string[] {
  return [...files]
    .filter(
      ({ rel, text }) =>
        !isTestFile(rel) && pickDawCalls(text).some((call) => !call.literal),
    )
    .map(({ rel }) => rel);
}

/**
 * A function body starting at `from`: a `{ ... }` block, or an expression
 * running to a `,` / `;` at depth 0 or to the bracket closing an outer call.
 */
function bodyAt(text: string, from: number): string {
  const start = skipSpace(text, from);
  if (text[start] === "{") {
    return text.slice(start, closeOf(text, start + 1, "{", "}"));
  }
  let depth = 0;
  let i = start;
  while (i < text.length) {
    const skipped = skipLiteral(text, i);
    if (skipped !== i) {
      i = skipped;
      continue;
    }
    const ch = text.charAt(i);
    if ("([{".includes(ch)) {
      depth += 1;
    } else if (")]}".includes(ch)) {
      depth -= 1;
      if (depth < 0) {
        return text.slice(start, i);
      }
    } else if ((ch === "," || ch === ";") && depth === 0) {
      return text.slice(start, i);
    }
    i += 1;
  }
  return text.slice(start);
}

/**
 * Where a function's body starts, given the index just past its parameter
 * list: past the `=>` of an arrow, or at the `{` of a `function` block,
 * after skipping an optional return-type annotation (`: number`,
 * `: { a: number }`, `: Pick<DawState, "a">`). `undefined` when neither
 * follows (the parentheses were not a parameter list).
 */
function bodyStartAfter(text: string, paramsEnd: number): number | undefined {
  let i = skipSpace(text, paramsEnd);
  if (text[i] === ":") {
    const typeStart = i + 1;
    let depth = 0;
    i = typeStart;
    while (i < text.length) {
      const skipped = skipLiteral(text, i);
      if (skipped !== i) {
        i = skipped;
        continue;
      }
      const ch = text.charAt(i);
      if (text.startsWith("=>", i)) {
        if (depth === 0) {
          break;
        }
        i += 2; // a function type's arrow, e.g. `: Array<() => void>`
        continue;
      }
      if (depth === 0 && ch === "{" && text.slice(typeStart, i).trim() !== "") {
        break; // a `function` block after a non-empty return type
      }
      if ("([{<".includes(ch)) {
        depth += 1;
      } else if (")]}>".includes(ch)) {
        depth -= 1;
        if (depth < 0) {
          return undefined;
        }
      } else if (depth === 0 && (ch === ";" || ch === ",")) {
        return undefined;
      }
      i += 1;
    }
  }
  if (text.startsWith("=>", i)) {
    return i + 2;
  }
  return text[i] === "{" ? i : undefined;
}

/** A parsed selector: its first parameter's name or destructuring pattern, and its body. */
type Selector = { param?: string; pattern?: string; body: string };

/**
 * The arrow or `function` expression starting at `from` (after optional
 * whitespace). A destructuring pattern is taken with balanced braces, so a
 * nested pattern stays whole; a parameter type annotation is skipped with
 * the rest of the parameter list, and a return-type annotation by
 * `bodyStartAfter`. `undefined` when no function starts there (e.g. a
 * named selector, `useDaw(pick)`).
 */
function selectorAt(text: string, from: number): Selector | undefined {
  const rest = text.slice(from);
  const bare = /^\s*(\w+)\s*=>/.exec(rest);
  if (bare) {
    return { param: bare[1], body: bodyAt(text, from + bare[0].length) };
  }
  const head = /^\s*(?:\bfunction\b\s*\w*\s*)?\(\s*/.exec(rest);
  if (!head) {
    return undefined;
  }
  const paramsStart = from + head[0].length;
  const paramsEnd = closeOf(text, paramsStart, "(", ")");
  const bodyStart = bodyStartAfter(text, paramsEnd);
  if (bodyStart === undefined) {
    return undefined;
  }
  const body = bodyAt(text, bodyStart);
  if (text[paramsStart] === "{") {
    const patternEnd = closeOf(text, paramsStart + 1, "{", "}");
    return { pattern: text.slice(paramsStart, patternEnd), body };
  }
  const name = /^\w+/.exec(text.slice(paramsStart));
  return name ? { param: name[0], body } : undefined;
}

/** Hot-field reads by one parsed selector (see `hotFieldReads`). */
function selectorReads({ param, pattern, body }: Selector): string[] {
  if (pattern !== undefined) {
    return [...pattern.matchAll(HOT_FIELD_NAME)].map((f) => `{ ${f[1]} }`);
  }
  if (param === undefined || param === "s") {
    return []; // `s.<field>` is already counted by HOT_FIELD_READ
  }
  const paramRead = new RegExp(
    `\\b${param}\\.(${HOT_FIELD_ALTERNATION})\\b`,
    "g",
  );
  return [...body.matchAll(paramRead)].map((f) => f[0]);
}

/**
 * Hot-field reads in `text`: any `s.<field>`, plus, in a store selector,
 * `<param>.<field>` for a parameter of any other name and any hot field named
 * in a (possibly nested) destructuring parameter (reported as `{ field }`).
 * A store selector is an arrow or `function` expression passed inline to
 * `useDaw` / `useDawStore` / `useShallow`, or any arrow or `function` whose
 * first parameter's type names `DawState` (a hoisted selector). Handler
 * reads (`useDawStore.getState().field`, `ctx.field`) never match. Brackets
 * inside strings, template literals and comments do not end a selector early.
 */
function hotFieldReads(text: string): string[] {
  const reads = [...text.matchAll(HOT_FIELD_READ)].map((m) => m[0]);
  for (const { keys } of pickDawCalls(text)) {
    reads.push(...keys.filter((key) => HOT_FIELD_SET.has(key)));
  }
  const starts = new Set([
    ...[...text.matchAll(SELECTOR_CALL)].map(
      (m) => (m.index ?? 0) + m[0].length,
    ),
    ...[...text.matchAll(TYPED_SELECTOR)].map((m) => m.index ?? 0),
  ]);
  for (const from of starts) {
    const selector = selectorAt(text, from);
    if (selector !== undefined) {
      reads.push(...selectorReads(selector));
    }
  }
  return reads;
}

function isTestFile(rel: string): boolean {
  return /\.test\.[jt]sx?$/.test(rel);
}

type AllowEntry = { file: string; reason: string };

/**
 * Files allowed to read a hot field directly: leaves that isolate a hot
 * field's own re-renders from their ancestors (playhead/scroll/presence/
 * pointer ticks), and non-component code (command context, store slices,
 * pure math) that legitimately reads current transport/presence state
 * outside of React render. Every other file must select hot fields only
 * through a memoized leaf like these.
 */
const HOT_FIELD_ALLOWLIST: readonly AllowEntry[] = [
  {
    file: "commands/context.ts",
    reason: "builds the command ctx snapshot at execute time, not render",
  },
  {
    file: "commands/comments.ts",
    reason:
      "a comment drafted with nothing selected pins to the playhead when the command runs, not in render",
  },
  {
    file: "stage/edit/InsertSegmentHost.tsx",
    reason:
      "reads the playhead once when the Insert segment card opens, not in render",
  },
  {
    file: "commands/editVerbs.ts",
    reason:
      "Split and Record read the playhead when the verb runs, not in render",
  },
  {
    file: "commands/rangeActions.ts",
    reason:
      "arming a range seeds its draft from the playhead when the command runs, not in render",
  },
  {
    file: "commands/navigation.ts",
    reason:
      "Go to reads the roster entry of the person chosen when the command runs, not in render",
  },
  {
    file: "commands/editing.ts",
    reason:
      "falls back to the current playhead when a blade atTime arg is omitted",
  },
  {
    file: "review/ContextStrip.tsx",
    reason:
      "leaf that isolates the playhead's re-renders to the overview strip",
  },
  {
    file: "comments/commentAnchor.ts",
    reason: "pure anchor resolution: a post reads it once",
  },
  {
    file: "hooks/useAudioTransport.ts",
    reason: "drives audio transport from the live playhead",
  },
  {
    file: "hooks/useFollowTransport.ts",
    reason:
      "computes follow-mode transport targets from presence and the playhead",
  },
  {
    file: "hooks/useFollowUi.ts",
    reason: "derives follow-mode UI state from the presence roster",
  },
  {
    file: "stage/edit/script/useScriptCarets.ts",
    reason:
      "draws other people's carets in the Script from the presence roster; the pane memoizes on the carets it gets",
  },
  {
    file: "hooks/useFollowViewport.ts",
    reason: "derives follow-mode viewport targets from the presence roster",
  },
  {
    file: "hooks/useProxyTransport.ts",
    reason: "mirrors the live playhead to a proxy transport",
  },
  {
    file: "hooks/useSnapTicks.ts",
    reason:
      "computes snap ticks from the live playhead and split guide position",
  },
  {
    file: "timeline/useLaneSnapFocus.ts",
    reason:
      "resolves active split and paused-playhead clip ids once per lane from splitHoverSec and playheadSec",
  },
  {
    file: "stage/dialogs/CommandPalette.tsx",
    reason:
      "leaf that reads the presence roster itself, only while open, for its People rows",
  },
  {
    file: "presence/useRosterJoinAnnouncements.ts",
    reason:
      "draws nothing; reads the presence roster to speak joins and leaves",
  },
  {
    file: "stage/frame/AvatarStack.tsx",
    reason: "leaf that reads the presence roster itself",
  },
  {
    file: "presence/PresenceGhostLayer.tsx",
    reason: "leaf that reads the presence roster itself",
  },
  {
    file: "presence/usePresenceCursorSource.ts",
    reason: "publishes the local scroll position to presence",
  },
  {
    file: "presence/usePresencePublisher.ts",
    reason: "publishes the live playhead and scroll position to presence",
  },
  {
    file: "stage/edit/EditOverview.tsx",
    reason:
      "the overview strip's playhead follows the live playhead; only this memoized leaf renders it, so the Edit adapter does not re-render per frame",
  },
  {
    file: "stage/frame/usePlayerChapters.ts",
    reason:
      "reads the playhead only to find the chapter it is in; the Player dock and the Chapters sheet re-render when the chapter changes, with the readout",
  },
  {
    file: "stages/guest/GuestListen.tsx",
    reason:
      "selects the id of the comment within 15 s before the playhead, so the comments row re-renders when that id changes, not per frame",
  },
  {
    file: "stage/frame/usePlayerProps.ts",
    reason:
      "the Player bar's time readout and overview position follow the live playhead; only the PlayerBar subtree renders it",
  },
  {
    file: "stage/hosts/RecordTargetChip.tsx",
    reason:
      "leaf that reads the live playhead and the Edit selection for the chip's menu entries, so the Record stage does not re-render with them",
  },
  {
    file: "stage/edit/script/useScriptPlayback.ts",
    reason:
      "the selector turns the live playhead into a key of the playing words, so the Script re-renders only when a word changes",
  },
  {
    file: "stage/hosts/GuestScriptHost.tsx",
    reason:
      "the selector turns the live playhead into a key of the playing words, so the Script re-renders only when a word changes",
  },
  {
    file: "state/presenceSlice.ts",
    reason:
      "the presence slice's own actions read the playhead/roster to publish state",
  },
  {
    file: "state/stageSlice.ts",
    reason:
      "snapshots the live scroll into the leaving stage inside the switch action, not at render",
  },
  {
    file: "state/storeMath.ts",
    reason: "pure scroll/zoom math evaluated at the current scroll position",
  },
  {
    file: "state/transportSlice.ts",
    reason:
      "the transport slice's own actions read and update the live playhead",
  },
  {
    file: "timeline/CommentPlaybackBubble.tsx",
    reason: "leaf that reads the live playhead itself",
  },
  {
    file: "timeline/Playhead.tsx",
    reason: "leaf that reads the live playhead itself",
  },
  {
    file: "timeline/TimelinePresence.tsx",
    reason: "leaf that reads the presence roster itself",
  },
  {
    file: "timeline/useRulerWindow.ts",
    reason:
      "hook that reads the scroll chunk itself, for the ruler and presence",
  },
  {
    file: "timeline/useLaneViewportWindow.ts",
    reason:
      "returns a quantized horizontal viewport window string for long lanes so scroll ticks within a chunk never re-render TrackLane",
  },
  {
    file: "timeline/TimelineRuler.tsx",
    reason: "leaf that reads the live playhead and scroll itself",
  },
  {
    file: "timeline/TimelineLeaves.tsx",
    reason:
      "leaves that read hover and presence; the pill selects one boolean, not the playhead",
  },
  {
    file: "timeline/FixedPlayheadNeedle.tsx",
    reason: "leaf that reads the live playhead and scroll itself",
  },
  {
    file: "timeline/useFixedPlayheadScroll.ts",
    reason:
      "TimelineScrollSync and FixedPlayheadRecenter alone select hot scroll and transport fields; the parent hook selects only actions",
  },
  {
    file: "hooks/useVideoProgram.ts",
    reason:
      "the selector returns only the id of the shot under the playhead, so it re-renders at shot changes and not at 60 Hz",
  },
  {
    file: "hooks/useProgramSession.ts",
    reason:
      "reads the live playhead only inside a store subscription that ends an open pin on a playback break, never in render",
  },
  {
    file: "timeline/useTimelineFollow.ts",
    reason:
      "render-null leaf that follows the live playhead and scroll in a store subscription, never in render",
  },
  {
    file: "timeline/PieceWaveforms.tsx",
    reason:
      "reads the current scroll position to mount only the pieces near the view",
  },
  {
    file: "timeline/WaveformLayer.tsx",
    reason:
      "standalone layer reads the current scroll position to draw only the visible chunk",
  },
  {
    file: "timeline/waveformLaneEnv.ts",
    reason:
      "subscribes once per lane to scrollLeft and timelineViewportWidth so in-lane WaveformLayers do not subscribe individually to the store",
  },
  {
    file: "timeline/followTarget.ts",
    reason: "derives the follow target from the presence roster",
  },
  {
    file: "timeline/useVisibleChunks.ts",
    reason: "reads the current scroll position to draw only the visible chunk",
  },
  {
    file: "tracks/useVolumeEnvelopeDb.ts",
    reason:
      "selects the playhead only to a rounded dB (undefined without an envelope), so a consumer re-renders when its readout changes, not on every tick",
  },
];

/** Files with a hot-field read outside `allow` (excluding test files). Pure, for a planted-fixture test and the whole-src scan. */
function hotFieldOffenders(
  files: Iterable<{ rel: string; text: string }>,
  allow: readonly AllowEntry[],
): string[] {
  const allowed = new Set(allow.map((e) => e.file));
  const offenders: string[] = [];
  for (const { rel, text } of files) {
    if (isTestFile(rel) || allowed.has(rel)) {
      continue;
    }
    if (hotFieldReads(text).length > 0) {
      offenders.push(rel);
    }
  }
  return offenders;
}

describe("store governance", () => {
  it.each([
    ['useDaw(pickDaw("playheadSec"))', ["playheadSec"]],
    [
      'const select = pickDaw("sessionClients"); useDaw(select)',
      ["sessionClients"],
    ],
    ['useDaw(pickDaw<"playheadSec">("playheadSec"))', ["playheadSec"]],
    [
      'useDaw(pickDaw("playheadSec", "scrollLeft", "sessionClients", "pointerTrackId", "splitHoverSec"))',
      [
        "playheadSec",
        "scrollLeft",
        "sessionClients",
        "pointerTrackId",
        "splitHoverSec",
      ],
    ],
    ['// pickDaw("scrollLeft")\nconst label = "pickDaw(\'playheadSec\')";', []],
  ])("finds hot fields in pickDaw calls in %j", (text, expected) => {
    expect(hotFieldReads(text)).toEqual(expected);
  });

  it.each([
    ["pickDaw(keys)"],
    ['pickDaw("projectPath", keys)'],
    ["pickDaw(`projectPath`)"],
    ['pickDaw<"projectPath">(keys)'],
  ])("rejects nonliteral pickDaw arguments in %j", (text) => {
    expect(pickDawCalls(text)).toEqual([
      { keys: expect.any(Array), literal: false },
    ]);
  });

  it("reports nonliteral pickDaw calls in planted production files", () => {
    expect(
      nonLiteralPickDawCalls([
        { rel: "valid.ts", text: 'pickDaw("projectPath")' },
        {
          rel: "definition.ts",
          text: "function pickDaw<K extends string>(...keys: K[]) {}",
        },
        { rel: "comment.ts", text: "// pickDaw(keys)" },
        { rel: "string.ts", text: 'const example = "pickDaw(keys)"' },
        { rel: "invalid.ts", text: "pickDaw(keys)" },
        { rel: "invalid.test.tsx", text: "pickDaw(keys)" },
      ]),
    ).toEqual(["invalid.ts"]);
  });

  it("uses literal pickDaw arguments throughout production source", () => {
    expect(nonLiteralPickDawCalls(sourceFiles())).toEqual([]);
  });

  it.each([
    ["const { a } = useDaw();", 1],
    ["const s = useDawStore();", 1],
    ["const s = useDawStore(\n);", 1],
    ["useDaw(); useDawStore();", 2],
    ["const { a } = useDaw((s) => ({ a: s.a }));", 0],
    ["const a = useDawStore((s) => s.a);", 0],
    ["useDawStore.getState();", 0],
    ["const x = myuseDaw();", 0],
    ["const s = useDaw((s) => s);", 1],
    ["const s = useDawStore((state) => state);", 1],
    ["const s = useDaw(s => s);", 1],
    ["const s = useDawStore(\n  (s) => s,\n);", 1],
    ["const a = useDaw((s) => s.a);", 0],
    ["const t = useDaw((s) => t);", 0],
    ["const s = useDaw((s: DawState) => s);", 1],
    ["const s = useDawStore((s) => s, shallow);", 1],
    ["const s = useDawStore(useShallow((s) => s));", 1],
    ["const s = useDawStore(useShallow((s: DawState) => s));", 1],
    ["const s = useDaw((s) => { return s; });", 1],
    ["const a = useDaw((s: DawState) => s.a);", 0],
    ["const a = useDawStore((s) => s.a, shallow);", 0],
    ["const a = useDawStore(useShallow((s) => ({ a: s.a })));", 0],
    ["const a = useDaw((s) => { return s.a; });", 0],
    ["const a = useDawStore((s) => sx);", 0],
  ])("counts whole-store reads in %j", (text, expected) => {
    expect(wholeStoreReads(text)).toBe(expected);
  });

  it("reads the DAW store only through selectors outside tests", () => {
    const offenders: string[] = [];
    let scanned = 0;
    for (const file of walkTsFiles(SRC_ROOT)) {
      const rel = srcRelative(file);
      if (isTestFile(rel)) {
        continue;
      }
      scanned += 1;
      if (wholeStoreReads(readFileSync(file, "utf8")) > 0) {
        offenders.push(rel);
      }
    }
    expect(scanned).toBeGreaterThan(0);
    expect(offenders).toEqual([]);
  });

  it.each([
    ["useDaw((s) => ({ a: s.playheadSec }))", ["s.playheadSec"]],
    ["useDawStore((s) => s.scrollLeft)", ["s.scrollLeft"]],
    [
      "(s) => s.sessionClients.length + s.splitHoverSec",
      ["s.sessionClients", "s.splitHoverSec"],
    ],
    ["useDawStore.getState().pointerTrackId", []],
    ["useDawStore((s) => s.playheadSecs)", []],
    ["useDawStore((state) => state.playheadSec)", ["state.playheadSec"]],
    ["useDaw(({ sessionClients }) => sessionClients)", ["{ sessionClients }"]],
    ["useShallow((st) => ({ p: st.scrollLeft }))", ["st.scrollLeft"]],
    [
      "useDawStore(useShallow((st) => ({ p: st.scrollLeft })))",
      ["st.scrollLeft"],
    ],
    ["useDaw(({ playheadSec: p }: DawState) => p)", ["{ playheadSec }"]],
    ["useDawStore((state) => state.playheadSecs)", []],
    ["useDaw((st) => st.zoom); st.playheadSec", []],
    ["el.scrollLeft; ctx.playheadSec", []],
    [
      "useDaw(({ project: { tracks }, playheadSec }) => tracks)",
      ["{ playheadSec }"],
    ],
    [
      'useDaw(({ playheadSec }: Pick<DawState, "playheadSec">) => playheadSec)',
      ["{ playheadSec }"],
    ],
    [
      "const pick = (st: DawState) => st.playheadSec; useDaw(pick)",
      ["st.playheadSec"],
    ],
    ["useDaw(function (st) { return st.playheadSec; })", ["st.playheadSec"]],
    [
      "function pick(st: DawState) { return st.scrollLeft; }",
      ["st.scrollLeft"],
    ],
    ['const p = (st: Pick<DawState, "zoom">) => st.zoom; st.playheadSec', []],
    ["useDaw((st) => st.zoom, (a, b) => a === b); st.playheadSec", []],
    ["useDaw(pick)", []],
    [
      "function pick(st: DawState): number { return st.scrollLeft; }",
      ["st.scrollLeft"],
    ],
    [
      "const pick = (st: DawState): number => st.playheadSec;",
      ["st.playheadSec"],
    ],
    ["useDaw((st): number => st.playheadSec)", ["st.playheadSec"]],
    [
      "useDaw((st): { p: number } => ({ p: st.playheadSec }))",
      ["st.playheadSec"],
    ],
    ['useDaw((st) => st.mode === ")" || st.scrollLeft > 0)', ["st.scrollLeft"]],
    ["useDaw((st) => `${st.mode})` + st.splitHoverSec)", ["st.splitHoverSec"]],
    ["useDaw((st) => /* ) */ st.pointerTrackId)", ["st.pointerTrackId"]],
    [
      "useDaw((st) => {\n  // }\n  return st.sessionClients;\n})",
      ["st.sessionClients"],
    ],
    ['useDaw((st) => st.zoom + ")"); st.playheadSec', []],
  ])("finds hot field reads in %j", (text, expected) => {
    expect(hotFieldReads(text)).toEqual(expected);
  });

  it("flags a hot-field read outside the allowlist", () => {
    const files = [
      { rel: "timeline/TrackLane.tsx", text: "s.playheadSec" },
      { rel: "stage/frame/AvatarStack.tsx", text: "s.playheadSec" },
      { rel: "stage/frame/AvatarStack.test.tsx", text: "s.sessionClients" },
      {
        rel: "timeline/ClipBlock.tsx",
        text: "useDawStore((state) => state.pointerTrackId)",
      },
    ];
    expect(hotFieldOffenders(files, HOT_FIELD_ALLOWLIST)).toEqual([
      "timeline/TrackLane.tsx",
      "timeline/ClipBlock.tsx",
    ]);
  });

  it("finds no hot-field read outside the allowlist in the real source tree", () => {
    const offenders = hotFieldOffenders(sourceFiles(), HOT_FIELD_ALLOWLIST);
    expect(offenders).toEqual([]);
  });

  it.each(HOT_FIELD_ALLOWLIST)(
    "$file still reads a hot field (stale allowlist entry)",
    ({ file }) => {
      const text = readFileSync(join(SRC_ROOT, file), "utf8");
      expect(hotFieldReads(text).length).toBeGreaterThan(0);
    },
  );

  it.each(HOT_FIELD_ALLOWLIST)("$file has a non-empty reason", ({ reason }) => {
    expect(reason.trim().length).toBeGreaterThan(0);
  });

  it("keeps the DAW store free of waveform modules", () => {
    const text = readFileSync(join(SRC_ROOT, "state/dawStore.ts"), "utf8");
    expect(text).not.toMatch(/from\s+["'][./]*waveform\//);
  });
});

import { describe, expect, it } from "vitest";
import { sourceFiles } from "../test/sourceFiles";

const REVEAL_ARGUMENT: Readonly<Record<string, number>> = {
  setSelection: 1,
  commitRange: 1,
  selectTracks: 1,
  toggleTrackSelected: 2,
  selectClip: 3,
  seekTransport: 1,
};

const CALL =
  /(?<![\w$])(?<!function\s)(?<!:\s)(setSelection|commitRange|selectTracks|toggleTrackSelected|selectClip|seekTransport)\(/g;

const SILENT_SITES: Readonly<Record<string, number>> = {
  "timeline/useRangeGesture.ts": 2,
};

const SEEK_COMMAND = /executePointerCommand\(\s*"transport\.seek"\s*,/g;

const SURFACE_TAG: Readonly<Record<string, RegExp>> = {
  "timeline/": /^\{\s*shownOn:\s*\["timeline"\]\s*\}$/,
  "stage/edit/script/": /^\{\s*shownOn:\s*\["script"\]\s*\}$/,
};

function withoutComments(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/[^\n]*/g, "");
}

function callArguments(text: string, open: number): string[] {
  const parts: string[] = [];
  let depth = 0;
  let from = open + 1;
  for (let i = open; i < text.length; i++) {
    const ch = text[i];
    if (ch === '"' || ch === "'" || ch === "`") {
      const end = text.indexOf(ch, i + 1);
      i = end < 0 ? text.length : end;
    } else if (ch === "(" || ch === "[" || ch === "{") {
      depth++;
    } else if (ch === ")" || ch === "]" || ch === "}") {
      depth--;
      if (depth === 0) {
        const last = text.slice(from, i).trim();
        if (last) parts.push(last);
        return parts;
      }
    } else if (ch === "," && depth === 1) {
      parts.push(text.slice(from, i).trim());
      from = i + 1;
    }
  }
  return parts;
}

type Site = { name: string; reveal: string | undefined };

function sitesIn(text: string): Site[] {
  const code = withoutComments(text);
  const calls = [...code.matchAll(CALL)].map((match) => {
    const name = match[1] as string;
    const open = (match.index as number) + match[0].length - 1;
    return {
      name,
      reveal: callArguments(code, open)[REVEAL_ARGUMENT[name] as number],
    };
  });
  const commands = [...code.matchAll(SEEK_COMMAND)].map((match) => {
    const open = code.indexOf("(", match.index as number);
    const args = callArguments(code, open)[1] ?? "";
    return {
      name: 'executePointerCommand("transport.seek"',
      reveal: /\breveal\s*:\s*(\{[^}]*\}|null)/.exec(args)?.[1],
    };
  });
  return [...calls, ...commands];
}

function violations(prefix: string, rel: string, text: string): string[] {
  const sites = sitesIn(text);
  const silent = sites.filter(({ reveal }) => reveal === "null").length;
  const expected = SILENT_SITES[rel] ?? 0;
  const found = sites
    .filter(
      ({ reveal }) =>
        reveal === undefined ||
        !(SURFACE_TAG[prefix]?.test(reveal) || reveal === "null"),
    )
    .map(({ name, reveal }) => `${rel}: ${name}(…, ${reveal ?? "missing"})`);
  return silent === expected
    ? found
    : [...found, `${rel}: ${silent} silent sites, expected ${expected}`];
}

const isTestFile = (rel: string) =>
  /\.(test|stories)\.tsx?$/.test(rel) || rel.startsWith("test/");

describe("linked reveal call-site scanner", () => {
  it.each([
    ['setSelection(sel, { shownOn: ["timeline"] })', "timeline/", []],
    ["setSelection(sel, null)", "timeline/", ["silent"]],
    ["setSelection(a, null); setSelection(b, null)", "timeline/", ["silent"]],
    [
      'executePointerCommand("transport.seek", { sec })',
      "timeline/",
      ["missing"],
    ],
    [
      'executePointerCommand("transport.seek", { sec, reveal: { shownOn: ["timeline"] } })',
      "timeline/",
      [],
    ],
    ["setSelection(sel)", "timeline/", ["missing"]],
    ['setSelection(sel, { shownOn: ["script"] })', "timeline/", ["wrong"]],
    [
      'selectClip(id, track, {}, { shownOn: ["script"] })',
      "stage/edit/script/",
      [],
    ],
    ["seekTransport(sec)", "stage/edit/script/", ["missing"]],
    ["// setSelection(sel)", "timeline/", []],
    ["setSelection: (sel) => void", "timeline/", []],
    ["function setSelection(sel) {}", "timeline/", []],
  ])("scans %s under %s", (text, prefix, expected) => {
    const found = violations(prefix, "timeline/other.ts", text);
    expect(found.length > 0).toBe(expected.length > 0);
  });
});

describe("linked reveal governance", () => {
  it.each(Object.keys(SURFACE_TAG))(
    "tags every selection and seek call under %s with its own surface",
    (prefix) => {
      const offenders: string[] = [];
      let sites = 0;
      for (const { rel, text } of sourceFiles()) {
        if (!rel.startsWith(prefix) || isTestFile(rel)) continue;
        sites += sitesIn(text).length;
        offenders.push(...violations(prefix, rel, text));
      }
      expect(sites).toBeGreaterThan(0);
      expect(offenders).toEqual([]);
    },
  );
});

import { describe, expect, it } from "vitest";
import { sourceFiles } from "../test/sourceFiles";
import { isStoryOrTestFile } from "../test/storyGovernance";

const OWNERS = new Set([
  "presence/personIdentity.ts",
  "presence/personNames.ts",
]);
const NAME_SCOPE =
  /^(presence|stage|stages|hooks|commands|timeline|system|state)\//;
const RECORD_ROOM_FILES = new Set(["stage/hosts/RecordStage.tsx"]);
const NAMES_IMPORTERS = new Set(["stage/frame/personCard.ts"]);

const NAME_RULES: readonly { what: string; pattern: RegExp }[] = [
  { what: ".display_name read", pattern: /\.display_name\b/ },
  {
    what: "display_name destructured",
    pattern: /\{[^{}]*\bdisplay_name\b[^{}]*\}\s*=/,
  },
  {
    what: "roster .label read",
    pattern:
      /\b(client|c|peer|person|leader|follower|member|other|self)\??\.label\b|\btarget\?\.label\b/,
  },
  { what: "rosterDisplayName(", pattern: /\brosterDisplayName\(/ },
  { what: "disambiguatedNames(", pattern: /\bdisambiguatedNames\(/ },
  {
    what: "capitalize(...role...)",
    pattern: /\bcapitalize\([^)]*role[^)]*\)/i,
  },
  {
    what: "hand-built middot suffix",
    pattern: /·\s*\$\{\s*(n|num|number|seat|index|idx)\b/,
  },
  { what: "middot suffix literal", pattern: /["'`] ?·["'`]/ },
  { what: "Viewer fallback", pattern: /(\?\?|\|\|)\s*["'`]Viewer["'`]/ },
];

const IMPORT_RULES: readonly {
  what: string;
  pattern: RegExp;
  allowed: ReadonlySet<string>;
}[] = [
  {
    what: "personIdentitiesOf outside its owners",
    pattern: /\bpersonIdentitiesOf\b/,
    allowed: OWNERS,
  },
  {
    what: "presence/personNames outside its owners",
    pattern: /presence\/personNames["']|\.\/personNames["']/,
    allowed: new Set([...OWNERS, ...NAMES_IMPORTERS]),
  },
];

export function withoutComments(text: string): string {
  let out = "";
  let quote = "";
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];
    const two = text.slice(i, i + 2);
    if (quote) {
      out += ch;
      if (ch === "\\") {
        out += text[i + 1] ?? "";
        i += 1;
      } else if (ch === quote) {
        quote = "";
      }
    } else if (two === "//") {
      while (i < text.length && text[i] !== "\n") i += 1;
      i -= 1;
    } else if (two === "/*") {
      const end = text.indexOf("*/", i + 2);
      i = end < 0 ? text.length : end + 1;
    } else {
      if (ch === '"' || ch === "'" || ch === "`") quote = ch;
      out += ch;
    }
  }
  return out;
}

export function personNameOffenders(rel: string, source: string): string[] {
  if (isStoryOrTestFile(rel)) {
    return [];
  }
  const text = withoutComments(source);
  const found: string[] = [];
  const inNameScope =
    NAME_SCOPE.test(rel) && !OWNERS.has(rel) && !RECORD_ROOM_FILES.has(rel);
  if (inNameScope) {
    for (const { what, pattern } of NAME_RULES) {
      if (pattern.test(text)) {
        found.push(`${rel}: ${what}`);
      }
    }
  }
  for (const { what, pattern, allowed } of IMPORT_RULES) {
    if (!allowed.has(rel) && pattern.test(text)) {
      found.push(`${rel}: ${what}`);
    }
  }
  return found;
}

describe("one name and role for a person", () => {
  it("is produced only by presence/personIdentity.ts and presence/personNames.ts", () => {
    const offenders: string[] = [];
    for (const { rel, text } of sourceFiles()) {
      offenders.push(...personNameOffenders(rel, text));
    }
    expect(offenders).toEqual([]);
  });

  it.each([
    ["meta?.display_name ?? c.label", "const n = c.meta?.display_name ?? 1;"],
    ["meta.display_name ||", "const n = c.meta.display_name || 'x';"],
    ["destructured display_name", "const { display_name } = c.meta;"],
    ["capitalize(role)", "const r = capitalize(role);"],
    ["capitalize(c.role ?? '')", 'const r = capitalize(c.role ?? "");'],
    ["template label", "const t = `${c.label}`;"],
    ["hand-built middot", "const t = `${base} ·${n}`;"],
    ["middot literal", 'const t = base + " ·" + n;'],
    ["Viewer fallback", 'const r = role ?? "Viewer";'],
    ["peer label", "const t = peer?.label;"],
    ["target label", "const t = target?.label;"],
    ["leader label", "const t = leader.label;"],
    ["spaced middot template", "const t = `${base} · ${n}`;"],
    ["read after // in a string", "const t = 'a//' + c.meta.display_name;"],
    [
      "read after a url string",
      "const u = 'http://x'; const n = c.display_name;",
    ],
  ])("catches %s", (_what, source) => {
    expect(personNameOffenders("stage/frame/Foo.tsx", source)).not.toEqual([]);
  });

  it.each(["stages/edit/Foo.tsx", "hooks/useFoo.ts", "commands/foo.ts"])(
    "reads names in %s too",
    (rel) => {
      expect(
        personNameOffenders(rel, "const n = c.meta?.display_name;"),
      ).not.toEqual([]);
    },
  );

  it("catches an import of the pure helpers outside the owners", () => {
    expect(
      personNameOffenders(
        "stage/frame/Foo.tsx",
        'import { personIdentitiesOf } from "../../presence/personNames";',
      ),
    ).toHaveLength(2);
    expect(
      personNameOffenders(
        "record/Foo.tsx",
        'import { personIdentitiesOf } from "../presence/personNames";',
      ),
    ).toHaveLength(2);
  });

  it("ignores comments, tests, stories, record rooms and the owners", () => {
    const risky = "const n = c.meta?.display_name ?? c.label;";
    expect(personNameOffenders("stage/frame/Foo.tsx", `// ${risky}`)).toEqual(
      [],
    );
    expect(
      personNameOffenders("stage/frame/Foo.tsx", `/* ${risky} */`),
    ).toEqual([]);
    expect(personNameOffenders("stage/frame/Foo.test.tsx", risky)).toEqual([]);
    expect(personNameOffenders("stage/frame/Foo.stories.tsx", risky)).toEqual(
      [],
    );
    expect(personNameOffenders("record/Foo.tsx", risky)).toEqual([]);
    expect(personNameOffenders("stage/hosts/RecordStage.tsx", risky)).toEqual(
      [],
    );
    expect(personNameOffenders("presence/personNames.ts", risky)).toEqual([]);
  });
});

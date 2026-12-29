import { existsSync, readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT, srcRelative, walkTsFiles } from "./sourceFiles";
import {
  CATALOG_ONLY_MODULES,
  globPatterns,
  importsStorybook,
  isStoryOrTestFile,
  STORY_SUPPORT_MODULES,
  storyLeaks,
  storyTitleViolation,
} from "./storyGovernance";

describe("storyLeaks", () => {
  it.each([
    ["App.tsx", 'import * as s from "./ui/Button.stories";', 1],
    ["App.tsx", 'import { StyleGuide } from "./storybook/StyleGuide";', 1],
    ["App.tsx", 'const m = await import("./ui/Button.stories.tsx");', 1],
    ["App.tsx", 'export { default } from "./ui/Menu.stories";', 1],
    ["App.tsx", 'import { fn } from "storybook/test";', 1],
    ["App.tsx", 'import type { Meta } from "@storybook/react-vite";', 1],
    ["App.tsx", 'const s = require("storybook/test");', 1],
    ["App.tsx", 'const s = require("./ui/Button.stories");', 1],
    ["App.tsx", 'import Story = require("storybook/test");', 1],
    ["App.tsx", 'type Story = import("storybook/test").Mock;', 1],
    ["App.tsx", '// import "./ui/Button.stories";', 0],
    ["App.tsx", '/* require("storybook/test") */', 0],
    ["App.tsx", 'const example = `from "storybook/test"`;', 0],
    ["App.tsx", 'const example = "import storybook/test";', 0],
    [
      "App.tsx",
      'const url = "https://example.test/path"; import "storybook/test";',
      1,
    ],
    [
      "record/RecordApp.tsx",
      'import { recordStoryDecorator } from "./recordStoryDecorator";',
      1,
    ],
    [
      "App.tsx",
      'import { recordStoryDecorator } from "./record/recordStoryDecorator.tsx";',
      1,
    ],
    [
      "timeline/TrackLane.tsx",
      'import { timelineLaneStoryDecorator } from "./timelineLaneStoryDecorator";',
      1,
    ],
    ["App.tsx", 'const m = import.meta.glob("./**/*.tsx");', 1],
    ["App.tsx", 'const m = import.meta.glob("./**/*.stories.tsx");', 1],
    ["App.tsx", "const m = import.meta.glob(`./**/*.tsx`);", 1],
    ["App.tsx", 'const m = import.meta.glob<{ default: string }>("./a/*");', 1],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.tsx", "!**/*.stories.tsx"]);',
      0,
    ],
    [
      "App.tsx",
      "const m = import.meta.glob([`./**/*.tsx`, `!**/*.stories.tsx`]);",
      0,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.tsx", "!./other/*.stories.tsx"]);',
      1,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.ts", "./**/*.tsx", "!**/*.stories.ts"]);',
      1,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.ts", "!**/*.stories.d.ts"]);',
      1,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*", "!**/*.stories.*"]);',
      0,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.{ts,tsx}", "!**/*.stories.@(ts|tsx)"]);',
      0,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob("./icons/*.svg", { eager: true });',
      0,
    ],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.ts?(x)", "!**/*.stories.ts"]);',
      1,
    ],
    ["App.tsx", 'const m = import.meta.glob("./**/*.[jt]s?(x)");', 1],
    ["App.tsx", '// import.meta.glob("./**/*.tsx")', 0],
    ["App.tsx", '/* import.meta.glob("./*.tsx") */', 0],
    ["App.tsx", "const example = \"import.meta.glob('./**/*.tsx')\";", 0],
    ["App.tsx", 'const example = `import.meta.glob("./**/*.tsx")`;', 0],
    [
      "App.tsx",
      'const m = import.meta.glob(["./**/*.ts?(x)", "!**/*.stories.{ts,tsx}"]);',
      0,
    ],
    [
      "App.tsx",
      'import { Button } from "./ui";\nimport "./styles/daw.css";\nimport {\n  a,\n} from "../x";',
      0,
    ],
    [
      "record/RecordApp.tsx",
      'import { makeComment } from "../test/fixtures";',
      1,
    ],
    ["App.tsx", 'import { f } from "./test";', 1],
    ["App.tsx", 'import { a } from "./ui/Button.test";', 1],
    ["App.tsx", 'import { t } from "./testing/util";', 0],
    ["App.tsx", 'import { x } from "./storybookHelpers";', 0],
    [
      "../vite.config.ts",
      'import { r } from "./src/record/recordStoryDecorator";',
      1,
    ],
    ["../vite.config.ts", 'import { m } from "./src/test/fixtures";', 1],
    ["../vite.config.ts", 'import { b } from "./src/ui/Button";', 0],
  ] as const)("%s / %s -> %i leaks", (rel, src, expected) => {
    expect(storyLeaks(rel, src)).toHaveLength(expected);
  });
});

it.each([
  ['// import.meta.glob("./**/*.tsx")', []],
  ["const example = \"import.meta.glob('./**/*.tsx')\";", []],
  ['const modules = import.meta.glob("./**/*.tsx");', [["./**/*.tsx"]]],
  ["const modules = import.meta.glob(`./**/*.tsx`);", [["./**/*.tsx"]]],
  [
    "const modules = import.meta.glob([`./**/*.ts`, `!**/*.stories.ts`]);",
    [["./**/*.ts", "!**/*.stories.ts"]],
  ],
  [
    'const modules = import.meta.glob<{ default: string }>(["./**/*.ts", "!**/*.stories.ts"]);',
    [["./**/*.ts", "!**/*.stories.ts"]],
  ],
  [
    'const a = import.meta.glob("./a/*.tsx"); const b = import.meta.glob(["./b/*.ts", "!**/*.stories.ts"]);',
    [["./a/*.tsx"], ["./b/*.ts", "!**/*.stories.ts"]],
  ],
] as const)("extracts glob calls from syntax: %s", (source, expected) => {
  expect(globPatterns(source)).toEqual(expected);
});

it("classifies story, test and test-helper files", () => {
  expect(isStoryOrTestFile("ui/Button.stories.tsx")).toBe(true);
  expect(isStoryOrTestFile("record/LiveComments.stories.test.tsx")).toBe(true);
  expect(isStoryOrTestFile("ui/Button.test.tsx")).toBe(true);
  expect(isStoryOrTestFile("test/a11y.ts")).toBe(true);
  expect(isStoryOrTestFile("ui/Button.tsx")).toBe(false);
  expect(isStoryOrTestFile("record/recordStoryDecorator.tsx")).toBe(false);
  expect(isStoryOrTestFile("timeline/timelineLaneStoryDecorator.tsx")).toBe(
    false,
  );
  expect(isStoryOrTestFile("stage/frame/frameStoryDecorator.tsx")).toBe(false);
});

describe("stories stay out of the production bundle", () => {
  it("app code never imports stories, Storybook, story support, or test-only modules", () => {
    const offenders: string[] = [];
    for (const file of walkTsFiles(SRC_ROOT)) {
      const rel = srcRelative(file);
      if (
        isStoryOrTestFile(rel) ||
        STORY_SUPPORT_MODULES.has(rel) ||
        CATALOG_ONLY_MODULES.has(rel)
      ) {
        continue;
      }
      offenders.push(...storyLeaks(rel, readFileSync(file, "utf8")));
    }
    expect(offenders).toEqual([]);
  });

  it("keeps the story-support allowlist real", () => {
    for (const rel of STORY_SUPPORT_MODULES) {
      expect(existsSync(join(SRC_ROOT, rel))).toBe(true);
      expect(importsStorybook(readFileSync(join(SRC_ROOT, rel), "utf8"))).toBe(
        true,
      );
    }
  });

  it("keeps catalog-only modules real and independent of Storybook", () => {
    for (const rel of CATALOG_ONLY_MODULES) {
      expect(existsSync(join(SRC_ROOT, rel))).toBe(true);
      expect(importsStorybook(readFileSync(join(SRC_ROOT, rel), "utf8"))).toBe(
        false,
      );
    }
  });

  it("Storybook config globs stories from src", () => {
    const text = readFileSync(join(SRC_ROOT, "../.storybook/main.ts"), "utf8");
    expect(text).toContain('"../src/**/*.stories.@(ts|tsx)"');
  });

  it("Storybook preview uses the shared Studio theme wrappers (#209)", () => {
    const text = readFileSync(
      join(SRC_ROOT, "../.storybook/preview.ts"),
      "utf8",
    );
    expect(text).toContain("container: StudioDocsContainer");
    expect(text).toContain("StudioStoryTheme");
    expect(text).not.toContain('removeAttribute("data-theme")');
  });

  it("root build configs never import or glob stories", () => {
    const webRoot = join(SRC_ROOT, "..");
    const configs = readdirSync(webRoot).filter((name) =>
      /\.config\.[cm]?[jt]s$/.test(name),
    );
    expect(configs).toContain("vite.config.ts");
    const offenders = configs.flatMap((name) =>
      storyLeaks(`../${name}`, readFileSync(join(webRoot, name), "utf8")),
    );
    expect(offenders).toEqual([]);
  });
});

describe("Storybook title tiers", () => {
  it.each(["Atoms", "Molecules", "Organisms", "Templates"])(
    "accepts %s metadata",
    (tier) => {
      expect(
        storyTitleViolation(
          `const meta = { title: "${tier}/Button" }; export default meta;`,
        ),
      ).toBeNull();
    },
  );

  it.each([
    "System/AppHeader",
    "System/StatusRow",
    "Stages/Frame/Loading",
    "Stages/Home/Projects",
    "Stages/Record/JoinSheet",
    "Stages/Prepare/Sources",
    "Stages/Edit/Script",
    "Stages/Review/Queue",
    "Stages/Deliver/Export",
    "Stages/Guest/Lobby",
    // The app frame: surfaces every stage shares, such as the Invite sheet.
    "Stages/Frame/InviteSheet",
  ])("accepts the %s title", (title) => {
    expect(
      storyTitleViolation(`export default { title: "${title}" };`),
    ).toBeNull();
  });

  it.each([
    "System",
    "System/",
    "System/ ",
    " System/X",
    "System/A/B",
    "system/X",
    "Stages/Edit",
    "Stages/Edit/",
    "Stages//X",
    "Stages/Nope/X",
    "Stages/Edit/A/B",
    "stages/Edit/X",
    "Stages/edit/X",
    "Stages/Edit/ X",
  ])("rejects the %s title", (title) => {
    expect(
      storyTitleViolation(`export default { title: "${title}" };`),
    ).not.toBeNull();
  });

  it.each([
    ["unknown tier", 'export default { title: "Screens/Home" };'],
    ["empty name", 'export default { title: "Atoms/" };'],
    ["blank name", 'export default { title: "Atoms/ " };'],
    ["extra tier", 'export default { title: "Atoms/Forms/Button" };'],
    ["no title", "const meta = { component: Button }; export default meta;"],
    [
      "computed title",
      "const title = 'Atoms/Button'; export default { title };",
    ],
    [
      "story arg title",
      "const meta = {}; export const Default = { title: 'Atoms/Button' }; export default meta;",
    ],
    ["no default", "const meta = { title: 'Atoms/Button' };"],
    [
      "later spread override",
      "const other = { title: 'Screens/Home' }; export default { title: 'Atoms/Button', ...other };",
    ],
    [
      "later computed override",
      "export default { title: 'Atoms/Button', ['title']: 'Screens/Home' };",
    ],
    [
      "mutable metadata binding",
      "let meta = { title: 'Atoms/Button' }; meta = { title: 'Screens/Home' }; export default meta;",
    ],
    [
      "mutable alias",
      "const good = { title: 'Atoms/Button' }; let meta = good; meta = { title: 'Screens/Home' }; export default meta;",
    ],
    [
      "const metadata title mutation",
      "const meta = { title: 'Atoms/Button' }; meta.title = 'Screens/Home'; export default meta;",
    ],
    [
      "const metadata Object.assign mutation",
      "const meta = { title: 'Atoms/Button' }; Object.assign(meta, { title: 'Screens/Home' }); export default meta;",
    ],
    [
      "const metadata alias mutation",
      "const meta = { title: 'Atoms/Button' }; const alias = meta; alias.title = 'Screens/Home'; export default meta;",
    ],
    [
      "asserted metadata alias",
      "const meta = { title: 'Atoms/Button' }; const alias = meta as typeof meta; alias.title = 'Screens/Home'; export default meta;",
    ],
    [
      "asserted metadata write",
      "const meta = { title: 'Atoms/Button' }; (meta as typeof meta).title = 'Screens/Home'; export default meta;",
    ],
  ])("rejects %s", (_case, source) => {
    expect(storyTitleViolation(source)).not.toBeNull();
  });

  it("accepts assertions around a local metadata reference", () => {
    expect(
      storyTitleViolation(
        "const meta = { title: 'Atoms/Button' }; export default (meta satisfies Meta);",
      ),
    ).toBeNull();
  });

  it("accepts an earlier spread when a final literal title overrides it", () => {
    expect(
      storyTitleViolation(
        "const other = { title: 'Screens/Home' }; export default { ...other, title: 'Atoms/Button' };",
      ),
    ).toBeNull();
  });

  it("accepts a later computed key that cannot override title", () => {
    expect(
      storyTitleViolation(
        "export default { title: 'Atoms/Button', ['component']: Button };",
      ),
    ).toBeNull();
  });

  it("accepts a shadowed local metadata name", () => {
    expect(
      storyTitleViolation(
        "const meta = { title: 'Atoms/Button' }; function helper(meta: { title: string }) { meta.title = 'Screens/Home'; } export default meta;",
      ),
    ).toBeNull();
    expect(
      storyTitleViolation(
        "const meta = { title: 'Atoms/Button' }; function helper() { const meta = { title: 'Screens/Home' }; meta.title = 'Screens/Other'; } export default meta;",
      ),
    ).toBeNull();
    for (const source of [
      "try {} catch (meta) { meta.title = 'Screens/Home'; }",
      "try {} catch ({ meta }) { meta.title = 'Screens/Home'; }",
      "for (const meta of items) { meta.title = 'Screens/Home'; }",
      "for (const meta in items) { void meta; }",
      "for (const { meta } of items) { meta.title = 'Screens/Home'; }",
    ]) {
      expect(
        storyTitleViolation(
          `const meta = { title: 'Atoms/Button' }; ${source} export default meta;`,
        ),
      ).toBeNull();
    }
  });

  it("still rejects writes to the exported metadata around shadow scopes", () => {
    for (const source of [
      "try {} catch (meta) { meta.title = 'Screens/Home'; } meta.title = 'Screens/Other';",
      "for (const meta of Object.assign(meta, { title: 'Screens/Home' })) { meta.title = 'Other'; }",
      "for (const meta of items) { meta.title = 'Other'; } meta.title = 'Screens/Home';",
      "const helper = { [(Object.assign(meta, { title: 'Screens/Home' }), 'helper')]({ meta }: { meta: unknown }) {} };",
    ]) {
      expect(
        storyTitleViolation(
          `const meta = { title: 'Atoms/Button' }; ${source} export default meta;`,
        ),
      ).toBe("default-exported metadata must not be mutated or aliased");
    }
  });

  it("accepts a computed method key that does not mutate exported metadata", () => {
    expect(
      storyTitleViolation(
        "const meta = { title: 'Atoms/Button' }; const helper = { [String('helper')]({ meta }: { meta: unknown }) { meta.title = 'Screens/Home'; } }; export default meta;",
      ),
    ).toBeNull();
  });

  it("all checked-in stories have a sanctioned title", () => {
    const offenders = walkTsFiles(SRC_ROOT)
      .filter((file) => /\.stories\.(?:ts|tsx)$/.test(file))
      .flatMap((file) => {
        const reason = storyTitleViolation(readFileSync(file, "utf8"));
        return reason ? [`${srcRelative(file)}: ${reason}`] : [];
      });
    expect(offenders).toEqual([]);
  });
});

describe("hydrated story files", () => {
  it("never take the autodocs tag", () => {
    const offenders = walkTsFiles(SRC_ROOT)
      .filter((file) => /\.stories\.(?:ts|tsx)$/.test(file))
      .filter((file) => {
        const source = readFileSync(file, "utf8");
        const hydrates =
          source.includes("episodeBeforeEach") || source.includes(".hydrate(");
        return hydrates && source.includes('"autodocs"');
      })
      .map(srcRelative);
    expect(offenders).toEqual([]);
  });
});

describe("story files", () => {
  it("hold no assertions: a play only reaches the state the story shows", () => {
    const offenders = walkTsFiles(SRC_ROOT)
      .filter((file) => /\.stories\.(?:ts|tsx)$/.test(file))
      .filter((file) => /\bexpect\(/.test(readFileSync(file, "utf8")))
      .map(srcRelative);
    expect(offenders).toEqual([]);
  });
});

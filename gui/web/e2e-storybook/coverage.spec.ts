import { readFileSync } from "node:fs";
import {
  test as base,
  type ConsoleMessage,
  devices,
  expect,
  type Page,
} from "@playwright/test";
import { expectStoryAxeClean } from "../e2e/axe";
import { isStorybookOnly, SHELL_TITLES } from "../src/test/storySweepPolicy";
import { storybookUrl } from "./server";
import { expectRootFit, expectShellFit } from "./shellFit";
import { emit } from "./storyChannel";
import { type StoryTheme, storyUrl } from "./storyUrl";

interface IndexEntry {
  id: string;
  title: string;
  name: string;
  type: string;
  tags?: string[];
}

const PHONE = 360;
const WIDE = 1280;
const THEMES: StoryTheme[] = ["light", "dark"];

/**
 * Each worker opens Storybook once and moves between stories through the
 * preview channel, as the Storybook UI does, so a story costs a render and an
 * axe run rather than a page load. Only stories tagged `storybook-only` run
 * here; the in-browser sweep skips them because they need the Storybook
 * runtime. A story is checked at every width on that live page. A story tagged
 * `wide-only` cannot render at the phone width, so it is checked at 1280 only
 * and must say why in `parameters.wideOnlyReason`. A story named for a phone
 * width is checked at 360 only, and never carries `wide-only`.
 */
const isPhoneStory = (story: IndexEntry) => /\bphone\b/i.test(story.name);
const widthsFor = (story: IndexEntry) =>
  story.tags?.includes("wide-only")
    ? [WIDE]
    : isPhoneStory(story)
      ? [PHONE]
      : [PHONE, WIDE];

const ROOT_FIT_TITLES: string[] = [];

base.describe.configure({ mode: "parallel" });

const index = JSON.parse(
  readFileSync("storybook-static/index.json", "utf8"),
) as { entries: Record<string, IndexEntry> };

const stories = Object.values(index.entries).filter(
  (entry) => entry.type === "story",
);

base("the Storybook index lists catalog sections in sidebar order", () => {
  const sections = new Set(
    Object.values(index.entries).map((entry) => entry.title.split("/")[0]),
  );
  expect([...sections]).toEqual([
    "Style guide",
    "System",
    "Stages",
    "Atoms",
    "Molecules",
    "Organisms",
    "Templates",
  ]);
});

base("the geometry title sets name existing stories", () => {
  const titles = new Set(stories.map((story) => story.title));
  expect(
    [...SHELL_TITLES, ...ROOT_FIT_TITLES].filter((title) => !titles.has(title)),
  ).toEqual([]);
});

const STORYBOOK_ONLY_IDS = [
  "stages-edit-workspace--loading",
  "stages-edit-trackcolumn--loading",
  "templates-timeline--loading",
  "stages-deliver-podcast-listing--writing",
  "stages-review-host--find-more",
  "stages-review-host--find-more-busy",
  "stages-review-host--queue",
  "stages-review-host--queue-phone",
  "stages-review-host--unsure-words",
  "stages-review-host--unsure-words-phone",
  "stages-edit-speakerpopover--open",
  "stages-edit-savesegmentcard--open",
  "stages-edit-insertsegmentcard--open",
  "stages-home-kiteditorsheet--empty",
  "stages-home-kiteditorsheet--filled",
  "stages-home-kiteditorsheet--start-order-warning",
  "stages-home-kiteditorsheet--new-version",
  "stages-home-kiteditorsheet--name-error",
  "stages-home-kiteditorsheet--saving",
  "stages-home-kiteditorsheet--server-error",
  "stages-home-kiteditorsheet--no-segments",
  "stages-home-kiteditorsheet--phone",
  "stages-home-kitimportpreview--adding",
  "stages-home-kitimportpreview--adds",
  "stages-home-kitimportpreview--adds-as-new-version",
  "stages-home-kitimportpreview--already-in-library",
  "stages-home-kitimportpreview--busy-library",
  "stages-home-kitimportpreview--checking",
  "stages-home-kitimportpreview--mixed-entries",
  "stages-home-kitimportpreview--partial-retry",
  "stages-home-kitimportpreview--phone",
  "stages-home-kitimportpreview--refused",
  "stages-home-kitimportpreview--too-large",
  "stages-home-segmentimportpreview--adding",
  "stages-home-segmentimportpreview--adds",
  "stages-home-segmentimportpreview--adds-as-new-version",
  "stages-home-segmentimportpreview--already-in-library",
  "stages-home-segmentimportpreview--busy-library",
  "stages-home-segmentimportpreview--checking",
  "stages-home-segmentimportpreview--phone",
  "stages-home-segmentimportpreview--refused",
];

const storybookOnly = stories.filter(isStorybookOnly);

base(
  "exactly the stories the in-browser sweep cannot run carry storybook-only",
  () => {
    expect(storybookOnly.map((story) => story.id).sort()).toEqual(
      [...STORYBOOK_ONLY_IDS].sort(),
    );
  },
);

base("no phone-named story is tagged wide-only", () => {
  expect(
    stories
      .filter(
        (story) => isPhoneStory(story) && story.tags?.includes("wide-only"),
      )
      .map((story) => story.id),
  ).toEqual([]);
});

type PreviewWindow = {
  __STORYBOOK_PREVIEW__?: {
    currentRender?: {
      id?: string;
      phase?: string;
      story?: { parameters?: { wideOnlyReason?: unknown } };
    };
  };
};

const test = base.extend<object, { storybook: Page }>({
  storybook: [
    async ({ browser }, use) => {
      const context = await browser.newContext({
        ...devices["Desktop Chrome"],
        baseURL: storybookUrl,
      });
      const page = await context.newPage();
      await page.goto(storyUrl(stories[0].id, { theme: "light" }));
      await use(page);
      await context.close();
    },
    { scope: "worker" },
  ],
});

const renderSettled = (page: Page, id?: string) =>
  page.waitForFunction(
    (storyId) => {
      const render = (window as unknown as PreviewWindow).__STORYBOOK_PREVIEW__
        ?.currentRender;
      return (
        render !== undefined &&
        (storyId === undefined || render.id === storyId) &&
        (render.phase === "finished" || render.phase === "errored")
      );
    },
    id,
    { timeout: 20_000 },
  );

async function settle(page: Page) {
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
}

for (const theme of THEMES) {
  for (const story of storybookOnly) {
    test(`${story.title} / ${story.name} in ${theme}`, async ({
      storybook: page,
    }) => {
      const [first, ...rest] = widthsFor(story);
      await page.setViewportSize({ width: first, height: 900 });
      const errors: string[] = [];
      const onError = (error: Error) => errors.push(error.message);
      const onConsole = (message: ConsoleMessage) => {
        if (message.type() !== "error") return;
        if (message.location().url.endsWith("/favicon.ico")) return;
        errors.push(`${message.text()} (${message.location().url})`);
      };
      page.on("pageerror", onError);
      page.on("console", onConsole);
      try {
        if ((await page.locator("html").getAttribute("data-theme")) === theme) {
          await emit(page, "setCurrentStory", {
            storyId: story.id,
            viewMode: "story",
          });
        } else {
          await page.goto(storyUrl(story.id, { theme }));
          await expect(page.locator("html")).toHaveAttribute(
            "data-theme",
            theme,
          );
        }
        await renderSettled(page, story.id);
        await expect(page.locator("body.sb-show-errordisplay")).toHaveCount(0);
        if (story.tags?.includes("wide-only")) {
          const reason = await page.evaluate(
            () =>
              (window as unknown as PreviewWindow).__STORYBOOK_PREVIEW__
                ?.currentRender?.story?.parameters?.wideOnlyReason,
          );
          expect(
            typeof reason === "string" && reason.trim() !== "",
            "a wide-only story sets parameters.wideOnlyReason",
          ).toBe(true);
        }
        await page.evaluate(() => document.fonts.ready);

        for (const width of [first, ...rest]) {
          await test.step(`at ${width}`, async () => {
            if (width !== first) {
              await page.setViewportSize({ width, height: 900 });
              await settle(page);
            }
            if (SHELL_TITLES.includes(story.title))
              await expectShellFit(page, width);
            else if (ROOT_FIT_TITLES.includes(story.title))
              await expectRootFit(page, width);
            const documentWidth = await page.evaluate(
              () => document.documentElement.scrollWidth,
            );
            expect(documentWidth).toBeLessThanOrEqual(width);
            await expectStoryAxeClean(page);
            expect(errors).toEqual([]);
          });
        }
      } finally {
        page.off("pageerror", onError);
        page.off("console", onConsole);
      }
    });
  }
}

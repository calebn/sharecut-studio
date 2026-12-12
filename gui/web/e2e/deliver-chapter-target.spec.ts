import fs from "node:fs";
import { expect, test } from "@playwright/test";
import type { FeedView, Served } from "../src/types/feedView";
import type { ProjectView } from "../src/types/project";
import { assertDisposableE2eProject } from "./env";
import { createRelocatedE2eProject } from "./liveProject";
import { readyPodcastListing } from "./podcastListingFixture";
import { withShareableProject } from "./shareableProject";
import { openDeliverOutput, openProject } from "./stageNav";

const chapters = [
  { time: 1.2, title: "Opening" },
  { time: 7.4, title: "" },
];

function chapterProject(prefix: string) {
  const fixture = createRelocatedE2eProject(prefix);
  assertDisposableE2eProject(fixture.projectPath);
  const document = JSON.parse(fs.readFileSync(fixture.projectPath, "utf8")) as {
    editorial: { chapters: typeof chapters };
  };
  document.editorial.chapters = chapters;
  fs.writeFileSync(fixture.projectPath, JSON.stringify(document));
  return fixture;
}

const warning = {
  key: "item.chapters",
  severity: "warn",
  platform: null,
  message: "A chapter at 0:07 has no title",
  fix: null,
  chapterAt: 7.4,
} as const;

for (const phone of [false, true]) {
  test.describe(`${phone ? "phone" : "wide"} host chapter target`, () => {
    test.use({
      viewport: phone
        ? { width: 390, height: 844 }
        : { width: 1280, height: 800 },
    });
    for (const { action, chapterAt, exact } of [
      { action: "strip", chapterAt: 7.4, exact: true },
      { action: "Checks", chapterAt: 7.4, exact: true },
      { action: "strip", chapterAt: 7.6, exact: false },
    ] as const) {
      test(`${exact ? "single chapter warning focuses its title" : "stale chapter target falls back to the list"} from ${action}`, async ({
        page,
        baseURL,
      }) => {
        const origin = new URL(baseURL!).origin;
        const finding = { ...warning, chapterAt };
        const view: FeedView = { ...readyPodcastListing, findings: [finding] };
        await page.route("**/api/feed*", async (route) => {
          const url = new URL(route.request().url());
          if (
            url.origin === origin &&
            url.pathname === "/api/feed" &&
            route.request().method() === "GET"
          )
            return route.fulfill({
              json: { view, itemXml: "<item/>" } satisfies Served,
            });
          return route.continue();
        });
        await withShareableProject(
          async (projectPath) => {
            const snapshot = async () => {
              const response = await page.request.get(
                `/api/project?path=${encodeURIComponent(projectPath)}&phase=full`,
              );
              expect(response.ok()).toBe(true);
              const project = (await response.json()) as ProjectView;
              return {
                chapters: project.chapters,
                historyHead: project.history.head_id,
              };
            };
            const before = await snapshot();
            expect(
              before.chapters.map(({ time, title }) => ({ time, title })),
            ).toEqual(chapters);
            await openProject(page, projectPath, { stage: "deliver" });
            await openDeliverOutput(page, "Show notes and feed");
            const feed = page.getByRole("region", {
              name: phone ? "Podcast listing" : "Show notes and feed",
            });
            if (action === "Checks") {
              await feed.getByText("Checks", { exact: true }).click();
            }
            await feed
              .locator(action === "strip" ? ".fd-strip" : ".fd-checks")
              .getByRole("button", { name: /^Edit chapters/ })
              .click();
            const region = page.getByRole("region", {
              name: "Chapters",
              exact: true,
            });
            const target = region.getByRole("textbox", {
              name: "Title of chapter 2",
            });
            await expect(target).toBeVisible();
            if (exact) {
              await expect(target).toBeFocused();
              await expect(target).toBeInViewport();
            } else {
              await expect(target).not.toBeFocused();
              if (phone) {
                await expect(
                  region.locator("button, input").first(),
                ).toBeFocused();
              } else {
                await expect(
                  region.getByRole("heading", {
                    name: "Chapters",
                    exact: true,
                  }),
                ).toBeFocused();
              }
            }
            expect(await snapshot()).toEqual(before);
          },
          undefined,
          chapterProject,
        );
      });
    }
  });
}

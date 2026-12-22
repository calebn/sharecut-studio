import fs from "node:fs";
import { expect, type Page, type Route, test } from "@playwright/test";
import { createRelocatedE2eProject } from "./liveProject";
import { withShareableProject } from "./shareableProject";
import { expandPlayer, openProject, setAudition } from "./stageNav";

const DECISION = {
  proposal_origin: "programmatic",
  boundary_intent: "programmatic",
  track_id: "reference",
  type: "remove",
  applied: false,
  review_required: true,
};

function fillerProject(prefix: string) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.editorial.edit_decisions = [
    { ...DECISION, id: "um-1", start: 3.6, end: 3.8, reason: "filler:um" },
    { ...DECISION, id: "um-2", start: 6.25, end: 6.45, reason: "filler:um" },
  ];
  data.editorial.edit_log = [];
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

type Side = "A" | "B";

const cardAb = (page: Page) => page.locator(".rv-stage .sys-ab");
const barAb = (page: Page) => page.locator(".sys-player-ab");

const barName = (side: Side) =>
  new RegExp(`^(${side} )?${side === "A" ? "Original" : "Edited"}$`);

async function expectGroup(
  group: ReturnType<typeof cardAb>,
  side: Side,
  nameOf: (side: Side) => string | RegExp = (s) => s,
) {
  const other: Side = side === "A" ? "B" : "A";
  await expect(
    group.getByRole("button", { name: nameOf(side), exact: true }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(
    group.getByRole("button", { name: nameOf(other), exact: true }),
  ).toHaveAttribute("aria-pressed", "false");
}

async function expectSide(page: Page, side: Side) {
  await expectGroup(cardAb(page), side);
  await expectGroup(barAb(page), side, barName);
}

const pressCard = (page: Page, side: Side) =>
  cardAb(page).getByRole("button", { name: side, exact: true }).click();
const pressBar = (page: Page, side: Side) =>
  barAb(page)
    .getByRole("button", { name: barName(side), exact: true })
    .click();

function previewRequest(page: Page, mode: "current" | "suggested") {
  return page.waitForRequest((request) => {
    const url = new URL(request.url());
    return (
      url.pathname === "/api/pending-preview" &&
      url.searchParams.get("mode") === mode &&
      url.searchParams.get("pad_sec") === "3"
    );
  });
}

function collectAudio(page: Page) {
  const urls: string[] = [];
  page.on("request", (request) => {
    if (request.url().includes("/api/proxy/")) urls.push(request.url());
  });
  return urls;
}

async function openFiller(page: Page, projectPath: string) {
  await openProject(page, projectPath, { stage: "review" });
  const stage = page.locator(".rv-stage");
  await expect(stage).toBeVisible();
  // Wait for /api/transcript-check to settle so the first ArrowDown always
  // lands on the first filler item rather than racing onto the second.
  await expect(
    stage.getByRole("heading", { name: "Check the transcript before cutting" }),
  ).toBeVisible();
  await stage.focus();
  await page.keyboard.press("ArrowDown");
  await expect(cardAb(page)).toBeVisible();
}

const SHELLS = [
  { name: "laptop 1280x800", width: 1280, height: 800, touch: false },
  { name: "tablet 820x1180", width: 820, height: 1180, touch: true },
  { name: "phone 390x844", width: 390, height: 844, touch: true },
] as const;

for (const shell of SHELLS) {
  test.describe(`${shell.name} window`, () => {
    test.use({
      viewport: { width: shell.width, height: shell.height },
      hasTouch: shell.touch,
      isMobile: shell.touch,
    });

    test(`card and bar A/B agree after every press (${shell.name})`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openFiller(page, projectPath);
          await expectSide(page, "B");

          const current = previewRequest(page, "current");
          await pressCard(page, "A");
          await current;
          await expectSide(page, "A");

          await pressBar(page, "B");
          await expectSide(page, "B");

          await page.locator(".rv-stage").focus();
          await page.keyboard.press("a");
          await expectSide(page, "A");

          await setAudition(page, "fx");
          await expectSide(page, "B");

          await pressBar(page, "A");
          await expectSide(page, "A");
          const suggested = previewRequest(page, "suggested");
          await pressCard(page, "B");
          await suggested;
          await expectSide(page, "B");
        },
        undefined,
        fillerProject,
      );
    });

    test(`a and b pressed on the bar's own buttons move both controls (${shell.name})`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openFiller(page, projectPath);
          await expectSide(page, "B");
          const bar = barAb(page).getByRole("button");
          await bar.first().focus();
          const current = previewRequest(page, "current");
          await page.keyboard.press("a");
          await current;
          await expectSide(page, "A");
          await bar.last().focus();
          const suggested = previewRequest(page, "suggested");
          await page.keyboard.press("b");
          await suggested;
          await expectSide(page, "B");
        },
        undefined,
        fillerProject,
      );
    });

    test(`Hear options and Refresh are both reachable beside a stale mix (${shell.name})`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openFiller(page, projectPath);
          const player = page.getByRole("group", { name: "Player" });
          await expect(player.getByText("Mix out of date")).toBeVisible();
          await expect(
            player.getByRole("button", { name: "Hear options" }),
          ).toBeVisible();
          const refresh = page.getByRole("button", {
            name: "Refresh mix now",
            exact: true,
          });
          if (!(await refresh.isVisible())) await expandPlayer(page);
          await expect(refresh).toBeVisible();
          if (shell.touch) {
            const box = await refresh.boundingBox();
            expect(box?.height ?? 0).toBeGreaterThanOrEqual(44);
          }
        },
        undefined,
        fillerProject,
      );
    });

    test(`the side survives moving to the next item (${shell.name})`, async ({
      page,
    }) => {
      await withShareableProject(
        async (projectPath) => {
          await openFiller(page, projectPath);
          await pressCard(page, "A");
          await expectSide(page, "A");
          const kind = page.locator(".rv-stage .sys-decision-kind");
          const before = await kind.innerText();
          await page.locator(".rv-stage").focus();
          await page.keyboard.press("ArrowDown");
          await expect(kind).not.toHaveText(before);
          await expectSide(page, "A");
        },
        undefined,
        fillerProject,
      );
    });

    test(`Play after A keeps both on A (${shell.name})`, async ({ page }) => {
      await withShareableProject(
        async (projectPath) => {
          const audio = collectAudio(page);
          await openFiller(page, projectPath);
          const held: Route[] = [];
          await page.route("**/api/pending-preview?**", (route) => {
            held.push(route);
          });
          await pressCard(page, "A");
          await expect
            .poll(() =>
              held.some((route) => {
                const url = new URL(route.request().url());
                return (
                  url.searchParams.get("mode") === "current" &&
                  url.searchParams.get("pad_sec") === "3"
                );
              }),
            )
            .toBe(true);
          await expectSide(page, "A");
          const afterPlayStart = audio.length;
          await page.getByRole("button", { name: "Play", exact: true }).click();
          await expect(
            page.getByRole("button", { name: "Pause", exact: true }),
          ).toBeVisible();
          await expectSide(page, "A");
          await expect
            .poll(() =>
              audio.some(
                (url) =>
                  url.includes("/api/proxy/manifest") &&
                  url.includes("mode=original"),
              ),
            )
            .toBe(true);
          await expect
            .poll(
              () =>
                audio.filter((url) => url.includes("/api/proxy/original/"))
                  .length,
            )
            .toBeGreaterThan(0);
          expect(
            audio
              .slice(afterPlayStart)
              .some((url) => url.includes("mode=edited")),
          ).toBe(false);
          await page.unrouteAll({ behavior: "ignoreErrors" });
        },
        undefined,
        fillerProject,
      );
    });
  });
}

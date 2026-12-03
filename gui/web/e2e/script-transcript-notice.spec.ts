import { expect, type Page, test } from "@playwright/test";
import { NOTICE_SETTLE_MS } from "../src/hooks/useTranscriptStaleNotice";
import { expectPageAxeClean } from "./axe";
import { expectNoHorizontalScroll } from "./modelsMock";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openProject } from "./stageNav";
import { openScript } from "./transcriptEdit";
import { withBrowserPages } from "./twoBrowserPages";

const LAYOUTS = [
  { name: "1280x800 mouse", width: 1280, height: 800, touch: false },
  { name: "390x844 touch", width: 390, height: 844, touch: true },
  { name: "360x740 touch", width: 360, height: 740, touch: true },
] as const;

type View = {
  stale: boolean;
  pending: boolean;
  auto: boolean;
  mixBehind: boolean;
};

const DONE_JOB = {
  id: "render-notice-1",
  project_path: "",
  from_step: null,
  only_step: null,
  kind: "render_preview",
  label: "Render preview",
  status: "ok",
  current: null,
  total: null,
  message: "Done",
  error: null,
  elapsed_sec: 1,
  steps: [],
};

async function serveView(page: Page, view: View, statePath: string) {
  const served = { count: 0 };
  await page.route(
    (url) => new URL(url).pathname === statePath,
    async (route) => {
      const response = await route.fetch();
      const body = (await response.json()) as Record<string, unknown>;
      const project = (body.project ?? body.patch) as
        | Record<string, unknown>
        | undefined;
      if (!project) {
        await route.fulfill({ response, json: body });
        return;
      }
      project.pending_edits = [];
      const tracks = (project.tracks ?? []) as Record<string, unknown>[];
      for (const track of tracks) track.stem_is_fresh = !view.mixBehind;
      project.render_status = {
        needs_rerender: view.mixBehind,
        reconciliation: {
          stale: view.stale,
          pending: view.pending,
          auto: view.auto,
        },
        premix: { exists: true, stale_vs_stems: view.mixBehind },
        invalidations: [],
      };
      served.count += 1;
      await route.fulfill({ response, json: body });
    },
  );
  return served;
}

async function serveRender(page: Page, view: View) {
  const posts: string[] = [];
  await page.route("**/api/pipeline/render-preview", async (route) => {
    if (route.request().method() !== "POST") {
      await route.fallback();
      return;
    }
    posts.push(route.request().url());
    view.stale = false;
    await route.fulfill({ json: { job: { ...DONE_JOB, status: "queued" } } });
  });
  await page.route("**/api/pipeline/status**", async (route) => {
    if (posts.length === 0) {
      await route.fallback();
      return;
    }
    await route.fulfill({
      json: {
        running: false,
        job: DONE_JOB,
        jobs: [DONE_JOB],
        running_count: 0,
      },
    });
  });
  return posts;
}

const notice = (page: Page) => page.locator(".sys-script-notice");

for (const { name, width, height, touch } of LAYOUTS) {
  test.describe(`Transcript out of date at ${name}`, () => {
    test.use({
      viewport: { width, height },
      hasTouch: touch,
      isMobile: touch,
    });

    test("shows after the settle, updates once and clears when the transcript is fresh", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        const view: View = {
          stale: true,
          pending: false,
          auto: true,
          mixBehind: false,
        };
        await serveView(page, view, "/api/document/state");
        const posts = await serveRender(page, view);
        await openProject(page, projectPath);
        const script = await openScript(page);
        const header = page.getByRole("region", { name: "Script" });

        const update = notice(page).getByRole("button", {
          name: "Update transcript",
        });
        await expect(update).toBeVisible({ timeout: 15_000 });
        await expect(notice(page)).toContainText("Transcript out of date");
        await expect(update).toHaveText("Update");

        await expectNoHorizontalScroll(page);
        const title = notice(page).locator(".sys-status-title");
        const fit = await title.evaluate((el) => ({
          clipped: el.scrollWidth > el.clientWidth,
          ellipsis: getComputedStyle(el).textOverflow === "ellipsis",
          width: el.getBoundingClientRect().width,
        }));
        expect(fit.clipped).toBe(false);
        expect(fit.ellipsis).toBe(false);
        expect(fit.width).toBeGreaterThan(80);
        const box = (await update.boundingBox())!;
        expect(box.x + box.width).toBeLessThanOrEqual(width);
        const find = header.getByRole("button", { name: "Find in transcript" });
        const pin = header.getByRole("button", { name: "Follow the playhead" });
        const findBox = (await find.boundingBox())!;
        const pinBox = (await pin.boundingBox())!;
        const rowBox = (await notice(page).boundingBox())!;
        expect(Math.abs(findBox.y - pinBox.y)).toBeLessThanOrEqual(1);
        expect(rowBox.y).toBeGreaterThanOrEqual(findBox.y + findBox.height - 1);
        expect(rowBox.width).toBeGreaterThan(
          (await header.locator(".sys-script-header").boundingBox())!.width *
            0.85,
        );
        const bar = header.locator(".sys-script-header");
        const toolsRow = touch ? 45 : 41;
        expect(
          (await bar.boundingBox())!.height,
          "header with the notice row",
        ).toBeLessThanOrEqual(toolsRow + rowBox.height + 8);
        if (touch) {
          expect(box.width).toBeGreaterThanOrEqual(44);
          expect(box.height).toBeGreaterThanOrEqual(44);
        }
        await expect(
          header.getByRole("button", { name: "Find in transcript" }),
        ).toBeInViewport({ ratio: 1 });
        await expect(
          header.getByRole("button", { name: "Follow the playhead" }),
        ).toBeInViewport({ ratio: 1 });
        await expect(script.locator(".sys-script-word").first()).toBeVisible();
        await expectPageAxeClean(page, ".sys-script");

        await (touch ? update.tap() : update.click());
        await expect.poll(() => posts.length).toBe(1);
        await expect(notice(page).getByRole("button")).toHaveCount(0, {
          timeout: 15_000,
        });
        await expect(
          header.getByRole("button", { name: "Find in transcript" }),
        ).toBeFocused();
        expect(posts).toHaveLength(1);
        expect(
          (await bar.boundingBox())!.height,
          "header after the notice clears",
        ).toBeLessThanOrEqual(toolsRow);
      });
    });

    for (const [label, change] of [
      ["a reconcile is pending", { pending: true }],
      ["policy turns the reconcile off", { auto: false }],
      ["the mix is behind", { mixBehind: true }],
    ] as const) {
      test(`never shows while ${label}`, async ({ page }) => {
        await withShareableProject(async (projectPath) => {
          const view: View = {
            stale: true,
            pending: false,
            auto: true,
            mixBehind: false,
            ...change,
          };
          const served = await serveView(page, view, "/api/document/state");
          await page.clock.install();
          await openProject(page, projectPath);
          await openScript(page);
          await expect.poll(() => served.count).toBeGreaterThan(0);
          await page.clock.runFor(NOTICE_SETTLE_MS * 2);
          await expect(
            page.getByRole("button", { name: "Update transcript" }),
          ).toHaveCount(0);
        });
      });
    }
  });
}

test("an Editor share link never shows it, though it may refresh the mix", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [{}, { viewport: { width: 1280, height: 800 } }],
      async ([host, guest]) => {
        await openHostShare(host, projectPath);
        const token = await createReviewShare(host, projectPath, "editor");
        const view: View = {
          stale: true,
          pending: false,
          auto: true,
          mixBehind: false,
        };
        const served = await serveView(
          guest,
          view,
          `/api/review/${token}/daw/document/state`,
        );
        await guest.clock.install();
        await openGuestShare(guest, token);
        await expect
          .poll(() => served.count, { timeout: 15_000 })
          .toBeGreaterThan(0);
        await expect(guest.locator(".sys-script-word").first()).toBeVisible();
        await guest.clock.runFor(NOTICE_SETTLE_MS * 2);
        await expect(
          guest.getByRole("button", { name: "Update transcript" }),
        ).toHaveCount(0);
      },
    );
  });
});

import { expect, type Locator, type Page, test } from "@playwright/test";
import type { PipelineJobSnapshot } from "../src/types/pipeline";
import { registerClipCurrentnessSmoke } from "./clipCurrentnessSmoke";
import { e2eProjectPath } from "./env";
import { bouncedWavs } from "./exportFiles";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject, selectRangeSec, stageTab } from "./stageNav";

const actionBar = (page: Page) =>
  page.getByRole("group", { name: /^(Selection|Edit) actions$/ });

registerClipCurrentnessSmoke();
const toast = (page: Page) => page.locator(".ui-toast-region--app .ui-toast");

test("Export on a range writes a WAV in place and the toast offers Download", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await selectRangeSec(page, "1", "3");
    await actionBar(page)
      .getByRole("button", { name: "Export", exact: true })
      .click();

    await expect(toast(page)).toContainText(
      "Exported 0:01–0:03 (full mix) as WAV",
      { timeout: 60_000 },
    );
    await expect(
      toast(page).getByRole("button", { name: "Download" }),
    ).toBeVisible();
    await expect(stageTab(page, "edit")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await expect.poll(() => bouncedWavs(projectPath)).toHaveLength(1);

    await goToStage(page, "deliver");
    const group = page
      .getByRole("heading", { name: "Exports of a selection" })
      .locator("..");
    await expect(group.getByText("Unmastered export")).toBeVisible();
  });
});

test("the Export options choose the source and add an MP3", async ({
  page,
}) => {
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await selectRangeSec(page, "1", "3");
    await actionBar(page)
      .getByRole("button", { name: "Export options", exact: true })
      .click();
    const options = page.getByRole("dialog", { name: "Export options" });
    await expect(
      options.getByRole("button", { name: "Soloed" }),
    ).toBeDisabled();
    await options.getByRole("button", { name: "Also MP3" }).click();
    await page.keyboard.press("Escape");
    await actionBar(page)
      .getByRole("button", { name: "Export", exact: true })
      .click();

    await expect(toast(page)).toContainText(
      "Exported 0:01–0:03 (full mix) as WAV and MP3",
      { timeout: 60_000 },
    );
    await expect.poll(() => bouncedWavs(projectPath)).toHaveLength(1);
  });
});

const FAKE_ID = "bx";

async function fakeBounce(page: Page, status: "running" | "error") {
  const state = {
    status: status as PipelineJobSnapshot["status"],
    started: false,
  };
  const job = (): PipelineJobSnapshot => ({
    id: FAKE_ID,
    project_path: e2eProjectPath,
    from_step: null,
    only_step: null,
    kind: "bounce",
    status: state.status,
    current: null,
    total: null,
    message: state.status === "running" ? "Mixing bounce…" : null,
    error:
      state.status === "error"
        ? "Command '[ffmpeg…]' returned non-zero exit status 1."
        : null,
    elapsed_sec: 1,
    steps: [],
  });
  await page.route("**/api/export/bounce", (route) => {
    state.started = true;
    return route.fulfill({ json: { job_id: FAKE_ID, job: job() } });
  });
  await page.route("**/api/pipeline/status", async (route) => {
    if (!state.started) return route.fallback();
    const response = await route.fetch();
    const real = (await response.json()) as {
      running?: boolean;
      jobs?: PipelineJobSnapshot[];
      running_count?: number;
    };
    const fake = job();
    const live = fake.status === "running";
    await route.fulfill({
      response,
      json: {
        ...real,
        running: live || real.running === true,
        job: fake,
        jobs: [fake, ...(real.jobs ?? []).filter((j) => j.id !== FAKE_ID)],
        running_count: (real.running_count ?? 0) + (live ? 1 : 0),
      },
    });
  });
  await page.route(`**/api/pipeline/events?job_id=${FAKE_ID}*`, (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: "retry: 250\n\n",
    }),
  );
  await page.route("**/api/pipeline/cancel", (route) =>
    route.fulfill({ json: { job: job() } }),
  );
  return {
    finish: (next: PipelineJobSnapshot["status"]) => {
      state.status = next;
    },
  };
}

test("a range export that fails says so plainly in a toast", async ({
  page,
}) => {
  await fakeBounce(page, "error");
  await openProject(page, e2eProjectPath);
  await selectRangeSec(page, "1", "3");
  await actionBar(page)
    .getByRole("button", { name: "Export", exact: true })
    .click();
  await expect(toast(page)).toContainText(
    "Couldn't export 0:01–0:03 (full mix). Try Export again.",
    { timeout: 2_000 },
  );
  await expect(toast(page)).not.toContainText("Command");
});

test("a running range export shows in a toast whose Cancel stops it", async ({
  page,
}) => {
  const job = await fakeBounce(page, "running");
  await openProject(page, e2eProjectPath);
  await selectRangeSec(page, "1", "3");
  await actionBar(page)
    .getByRole("button", { name: "Export", exact: true })
    .click();
  await expect(toast(page)).toContainText("Exporting 0:01–0:03 (full mix)…");
  const stop = actionBar(page).getByRole("button", { name: "Cancel export" });
  await expect(stop.locator("svg.lucide-square")).toBeVisible();
  await toast(page).getByRole("button", { name: "Cancel" }).click();
  await expect(toast(page)).toContainText("Cancelling export…");
  job.finish("cancelled");
  await expect(toast(page)).toContainText("Export cancelled.", {
    timeout: 3_000,
  });
});

async function hittable(target: Locator): Promise<boolean> {
  return target.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const top = document.elementFromPoint(
      r.left + r.width / 2,
      r.top + r.height / 2,
    );
    return top !== null && (el === top || el.contains(top));
  });
}

async function toastOverlaps(page: Page, chrome: Locator[]): Promise<string[]> {
  const toastBox = await toast(page).boundingBox();
  if (!toastBox) return ["no toast"];
  const hits: string[] = [];
  for (const part of chrome) {
    const box = await part.boundingBox();
    if (!box) continue;
    const overlapX =
      Math.min(toastBox.x + toastBox.width, box.x + box.width) -
      Math.max(toastBox.x, box.x);
    const overlapY =
      Math.min(toastBox.y + toastBox.height, box.y + box.height) -
      Math.max(toastBox.y, box.y);
    if (overlapX > 1 && overlapY > 1) hits.push(JSON.stringify(box));
  }
  return hits;
}

test("phone: the running export toast clears the dock and keeps Cancel export reachable", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fakeBounce(page, "running");
  await openProject(page, e2eProjectPath);
  const dock = page.locator(".sys-actions--dock");
  await dock.getByRole("button", { name: "Export", exact: true }).click();
  await expect(toast(page)).toContainText("Exporting the full mix…");
  await expect(
    toast(page).getByRole("button", { name: "Cancel" }),
  ).toBeVisible();
  await expect
    .poll(() =>
      toastOverlaps(page, [
        page.getByRole("group", { name: "Player" }).first(),
        dock,
      ]),
    )
    .toEqual([]);
  const stop = dock.getByRole("button", { name: "Cancel export" });
  await expect(stop.locator("svg.lucide-square")).toBeVisible();
  expect(await hittable(stop)).toBe(true);
  expect(
    await hittable(toast(page).getByRole("button", { name: "Cancel" })),
  ).toBe(true);
});

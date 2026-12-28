import { readdir } from "node:fs/promises";
import { expect, type Locator, type Page, test } from "@playwright/test";
import type { PipelineJobSnapshot } from "../src/types/pipeline";
import { registerClipCurrentnessSmoke } from "./clipCurrentnessSmoke";
import { e2eProjectPath } from "./env";
import { bounceDir, bouncedWavs } from "./exportFiles";
import { setRootFontSize } from "./rootFontSize";
import { withShareableProject } from "./shareableProject";
import {
  goToStage,
  openDeliverOutput,
  openProject,
  openToolsIfFolded,
  selectRangeSec,
  stageTab,
} from "./stageNav";

const actionBar = (page: Page) =>
  page.getByRole("toolbar", { name: /^(Selection|Edit) actions$/ });

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: "ignoreErrors" });
});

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
    await openDeliverOutput(page, "Episode file");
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
    await options.getByRole("button", { name: "MP3 · 192 kbps" }).click();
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

for (const formats of [["m4a"], ["mp3"], ["mp3", "m4a"]]) {
  test(`a range can export the server-supplied ${formats.join("+")} presets without WAV`, async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await selectRangeSec(page, "1", "3");
      await actionBar(page)
        .getByRole("button", { name: "Export options", exact: true })
        .click();
      const options = page.getByRole("dialog", { name: "Export options" });
      for (const format of formats) {
        const button = options.getByRole("button", {
          name: format === "m4a" ? /M4A.*AAC/ : /MP3/,
        });
        await expect(button).toBeEnabled();
        await button.click();
      }
      await options.getByRole("button", { name: /WAV/ }).click();
      await page.keyboard.press("Escape");
      await actionBar(page)
        .getByRole("button", { name: "Export", exact: true })
        .click();
      await expect(toast(page)).toContainText(
        `Exported 0:01–0:03 (full mix) as ${formats.map((format) => format.toUpperCase()).join(" and ")}`,
        { timeout: 60_000 },
      );
      const names = (await readdir(bounceDir(projectPath))).filter(
        (name) => !name.startsWith("."),
      );
      expect(names.map((name) => name.split(".").at(-1)).sort()).toEqual(
        [...formats].sort(),
      );
    });
  });
}

test("phone 200% text can select M4A in Edit Export options", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await withShareableProject(async (projectPath) => {
    await openProject(page, projectPath);
    await setRootFontSize(page, 32);
    await expect(async () => {
      expect(await openToolsIfFolded(page)).toBe(true);
    }).toPass();
    const dock = page
      .getByRole("dialog", { name: "Tools" })
      .locator(".sys-actions--dock");
    const more = dock.getByRole("button", { name: "More", exact: true });
    if (await more.isVisible()) {
      await more.click();
      await page
        .getByRole("menuitem", { name: "Export options", exact: true })
        .click();
    } else {
      await dock
        .getByRole("button", { name: "Export options", exact: true })
        .click();
    }
    const options = page.getByRole("dialog", { name: "Export options" });
    const m4a = options.getByRole("button", { name: /M4A.*AAC/ });
    await m4a.click();
    await expect(m4a).toHaveAttribute("aria-pressed", "true");
    await options.getByRole("button", { name: /WAV/ }).click();
    await expect(m4a).toHaveAccessibleDescription(
      /Choose another format first/,
    );
    await expect(options).toBeVisible();
  });
});

const FAKE_ID = "bx";

async function fakeBounce(page: Page, status: "running" | "error") {
  const state = {
    status: status as PipelineJobSnapshot["status"],
    started: false,
    current: 1,
    total: 4,
    message: "Mixing bounce…",
    elapsed: 1,
  };
  const job = (): PipelineJobSnapshot => ({
    id: FAKE_ID,
    project_path: e2eProjectPath,
    from_step: null,
    only_step: null,
    kind: "bounce",
    status: state.status,
    current: state.current,
    total: state.total,
    message: state.status === "running" ? state.message : null,
    error:
      state.status === "error"
        ? "Command '[ffmpeg…]' returned non-zero exit status 1."
        : null,
    elapsed_sec: state.elapsed,
    steps: [],
  });
  await page.route("**/api/export/bounce", (route) => {
    state.started = true;
    return route.fulfill({ json: { job_id: FAKE_ID, job: job() } });
  });
  await page.route("**/api/pipeline/status", async (route) => {
    if (!state.started) return route.fallback();
    let response: Awaited<ReturnType<typeof route.fetch>>;
    try {
      response = await route.fetch();
    } catch (error) {
      const msg = error instanceof Error ? error.message : String(error);
      if (/Test ended|closed/i.test(msg)) return;
      throw error;
    }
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
    advance: (current: number, message: string, elapsed: number) => {
      Object.assign(state, { current, message, elapsed });
    },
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

for (const viewport of [
  { width: 1280, height: 900, text: "100%" },
  { width: 390, height: 844, text: "200%" },
]) {
  test(`range export shows live progress at ${viewport.width}px / ${viewport.text} and restores keyboard focus`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport);
    const job = await fakeBounce(page, "running");
    await openProject(page, e2eProjectPath);
    await page.addStyleTag({
      content: `html { font-size: ${viewport.text} !important; }`,
    });
    if (viewport.width !== 390) await selectRangeSec(page, "1", "3");
    const tools = page.getByRole("button", {
      name: /^Tools(, (Timeline|Script))?$/,
    });
    if (viewport.width === 390) {
      await expect(tools).toBeVisible();
      await openToolsIfFolded(page);
    }
    const controls =
      viewport.width === 390
        ? page
            .getByRole("dialog", { name: "Tools" })
            .locator(".sys-actions--dock")
        : actionBar(page);
    const button = controls.getByRole("button", {
      name: "Export",
      exact: true,
    });
    const more = controls.getByRole("button", { name: "More", exact: true });
    let exportControl = button;
    if (
      viewport.width === 390 &&
      !(await button.isVisible()) &&
      (await more.isVisible())
    ) {
      await more.click();
      exportControl = page.getByRole("menuitem", {
        name: "Export",
        exact: true,
      });
    }
    await expect(exportControl).toBeVisible();
    await exportControl.focus();
    await exportControl.press("Enter");
    if (viewport.width === 390)
      await expect(page.getByRole("dialog", { name: "Tools" })).toBeHidden();
    const cue = toast(page);
    const progress = cue.getByRole("progressbar", { name: "Export progress" });
    await expect(progress).toHaveAttribute("aria-valuenow", "25");
    await expect(cue).toContainText("Mixing bounce…");
    await expect(cue).not.toContainText("Elapsed");
    job.advance(2, "Trimming bounce range…", 4);
    await expect(progress).toHaveAttribute("aria-valuenow", "50");
    await expect(cue).toContainText("Trimming bounce range…");
    await expect(cue).toContainText("Elapsed 0:04");
    const detail = cue.locator(".ui-toast-progress-detail");
    const readable = await detail.evaluate((element) => {
      const textBox = element.getBoundingClientRect();
      const messageBox = element.parentElement!.getBoundingClientRect();
      return textBox.bottom <= messageBox.bottom + 1;
    });
    expect(readable).toBe(true);
    const cancel = cue.getByRole("button", { name: "Cancel" });
    expect(await hittable(cancel)).toBe(true);
    if (viewport.width === 390) await tools.focus();
    await cancel.focus();
    await cancel.press("Enter");
    await expect(cue).toContainText("Cancelling export…");
    const returnTarget =
      viewport.width === 390
        ? tools
        : page.getByRole("button", { name: "Close", exact: true }).first();
    await expect(returnTarget).toBeFocused();
    await expect(progress).toHaveCount(0);
    job.finish("cancelled");
    await expect(cue).toContainText("Export cancelled.");
    await expect(returnTarget).toBeFocused();
  });
}

test("terminal range export failure restores the focused Cancel to its original Export control", async ({
  page,
}) => {
  const job = await fakeBounce(page, "running");
  await openProject(page, e2eProjectPath);
  await selectRangeSec(page, "1", "3");
  const button = actionBar(page).getByRole("button", {
    name: "Export",
    exact: true,
  });
  await button.focus();
  await button.press("Enter");
  const cue = toast(page);
  const cancel = cue.getByRole("button", { name: "Cancel" });
  await expect(cancel).toBeEnabled();
  await cancel.focus();
  await expect(cancel).toBeFocused();
  job.finish("error");
  await expect(cue).toContainText(
    "Couldn't export 0:01–0:03 (full mix). Try Export again.",
  );
  await expect(cue.getByRole("progressbar")).toHaveCount(0);
  await expect(button).toBeFocused();
});

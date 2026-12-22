import fs from "node:fs";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { expectNoHorizontalScroll } from "./modelsMock";
import { expectPlaybackProgress, playButton } from "./playback";
import { setRootFontSize } from "./rootFontSize";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import {
  silenceWav,
  switchE2eProject,
  withShareableProject,
} from "./shareableProject";
import { goToStage, openProject, setAudition } from "./stageNav";
import { setTheme, withAppearance } from "./theme";
import { parseTimecodeSec } from "./timecode";

test.use({ hasTouch: true, isMobile: true });

function profileProject(prefix: string) {
  const copy = createScriptRecordingIdentityProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  data.timeline.clips = [
    { ...data.timeline.clips[0], source_end: 10, source_id: null },
  ];
  data.timeline.duration_sec = 10;
  fs.writeFileSync(copy.projectPath, JSON.stringify(data));
  const audio = silenceWav(10);
  for (let i = 0; i < 10 * 48000; i++) {
    audio.writeInt16LE(
      Math.round(4000 * Math.sin((2 * Math.PI * 180 * i) / 48000)),
      44 + 2 * i,
    );
  }
  fs.writeFileSync(path.join(copy.workspaceDir, "raw/primary.wav"), audio);
  return copy;
}

test("prepares exact profiles, reports progress and resumes only on idle", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      const recordsDir = path.join(
        path.dirname(projectPath),
        "artifacts/level_profiles",
      );
      const records = () =>
        fs.existsSync(recordsDir)
          ? fs.readdirSync(recordsDir).filter((item) => item.endsWith(".json"))
          : [];
      const units: number[] = [];
      let releaseFirst!: () => void;
      const firstHeld = new Promise<void>((resolve) => {
        releaseFirst = resolve;
      });
      const firstFetched = page.waitForRequest(
        (request) =>
          new URL(request.url()).pathname ===
          "/api/document/level-profile/warm",
      );
      // Hold the real reply so the user can pause before the next unit starts.
      await page.route(
        "**/api/document/level-profile/warm?*",
        async (route) => {
          const input = route.request().postDataJSON();
          units.push(input.sample_rate);
          const response = await route.fetch();
          if (units.length === 1) await firstHeld;
          await route.fulfill({ response });
        },
      );
      try {
        await openProject(page, projectPath, { stage: "prepare" });
        await setAudition(page, "raw");
        await firstFetched;
        await expect.poll(() => records().length).toBe(1);
        const pause = page.getByRole("button", {
          name: "Pause recording checks",
        });
        await expect(
          page.getByRole("progressbar", {
            name: "Checking recordings for edits",
          }),
        ).toHaveAttribute("aria-valuenow", "0");
        await appearance(page, "active", "Pause recording checks");
        const cancelReply = page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname ===
            "/api/document/level-profile/cancel",
        );
        await pause.click();
        await expect(page.getByText(/Pausing after this check/)).toBeVisible();
        // The backend already finished its real decode. This proves that Pause
        // requests cancellation, and the complete response still gets credit.
        expect(await (await cancelReply).json()).toEqual({
          status: "inactive",
        });
        const resumed = page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname ===
            "/api/document/level-profile/warm",
        );
        releaseFirst();
        expect(await (await resumed).json()).toEqual({ status: "ready" });
        await expect(
          page.getByText(/1 of 2 checks complete.*Paused/),
        ).toBeVisible();
        await appearance(page, "paused", "Resume recording checks");
        expect(units).toEqual([16000]);
        await goToStage(page, "edit");
        const clock = page.locator(".stage-frame-player .sys-player-now");
        const start = parseTimecodeSec(await clock.innerText());
        await playButton(page).click();
        await expect(
          page.getByRole("button", { name: "Pause", exact: true }),
        ).toBeVisible();
        await goToStage(page, "prepare");
        await expect(
          page.getByText(/1 of 2 checks complete.*Paused/),
        ).toBeVisible();
        await page
          .getByRole("button", { name: "Resume recording checks" })
          .click();
        await expect(
          page.getByText(/1 of 2 checks complete.*Waits while audio plays/),
        ).toBeVisible();
        await expectPlaybackProgress(clock, start + 3.25);
        expect(units).toEqual([16000]);
        await page.getByRole("button", { name: "Pause", exact: true }).click();
        const second = await page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname ===
            "/api/document/level-profile/warm",
        );
        expect(await second.json()).toEqual({ status: "ready" });
        expect(units).toEqual([16000, 8000]);
        expect(records()).toHaveLength(2);
        await expect(
          page.getByText("Checking recordings for edits"),
        ).toHaveCount(0);
      } finally {
        releaseFirst();
        await page.unrouteAll({ behavior: "wait" });
      }
    },
    switchE2eProject,
    profileProject,
  );
});

async function appearance(page: Page, state: string, name: string) {
  const cells = [320, 768, 1440].flatMap((width) =>
    [16, 32].map((rootFont) => ({
      viewport: { width, height: width < 768 ? 760 : 900 },
      rootFont,
    })),
  );
  for (const { cell, theme, reducedMotion } of withAppearance(cells)) {
    await page.setViewportSize(cell.viewport);
    await page.emulateMedia({
      reducedMotion: reducedMotion ? "reduce" : "no-preference",
    });
    await setTheme(page, theme);
    await setRootFontSize(page, cell.rootFont);
    const control = page.getByRole("button", { name });
    await expect(async () => {
      await control.scrollIntoViewIfNeeded({ timeout: 2000 });
      await expect(control).toBeInViewport({ timeout: 2000 });
    }).toPass({ timeout: 10000 });
    await expectNoHorizontalScroll(page);
    const box = (await control.boundingBox())!;
    expect(box.height).toBeGreaterThanOrEqual(43.5);
    expect(box.x).toBeGreaterThanOrEqual(-1);
    expect(box.x + box.width).toBeLessThanOrEqual(cell.viewport.width + 1);
    const shots = process.env.PROFILE_PROGRESS_SCREENSHOTS;
    if (
      shots &&
      ((cell.viewport.width === 320 && cell.rootFont === 32) ||
        (cell.viewport.width === 1440 && cell.rootFont === 16))
    ) {
      await page.screenshot({
        path: path.join(
          shots,
          `${state}-${cell.viewport.width}-${cell.rootFont}.png`,
        ),
      });
    }
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await setRootFontSize(page, 16);
  await setTheme(page, "light");
}

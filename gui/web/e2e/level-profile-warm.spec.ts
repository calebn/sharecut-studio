import fs from "node:fs";
import path from "node:path";
import { expect, test } from "@playwright/test";
import { expectPlaybackProgress, playButton } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import {
  silenceWav,
  switchE2eProject,
  withShareableProject,
} from "./shareableProject";
import { openProject, setAudition } from "./stageNav";
import { parseTimecodeSec } from "./timecode";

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

test("prepares exact profiles on idle open and resumes after real playback", async ({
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
      // Let the real request finish on the host, but delay its reply to the client
      // until Play starts. This makes the boundary between profiles deterministic.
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
        await openProject(page, projectPath);
        await setAudition(page, "raw");
        await firstFetched;
        await expect.poll(() => records().length).toBe(1);
        const clock = page.locator(".stage-frame-player .sys-player-now");
        const start = parseTimecodeSec(await clock.innerText());
        await playButton(page).click();
        await expect(
          page.getByRole("button", { name: "Pause", exact: true }),
        ).toBeVisible();
        const first = page.waitForResponse(
          (response) =>
            new URL(response.url()).pathname ===
            "/api/document/level-profile/warm",
        );
        releaseFirst();
        expect(await (await first).json()).toEqual({ status: "ready" });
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
      } finally {
        releaseFirst();
        await page.unrouteAll({ behavior: "wait" });
      }
    },
    switchE2eProject,
    profileProject,
  );
});

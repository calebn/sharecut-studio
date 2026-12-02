import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { playButton } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject, setAudition } from "./stageNav";

type Sample = { time: number; clock: string };
type ProbeWindow = Window & { mediaSamples?: Sample[]; rawPauses?: number[] };

async function observeOriginal(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const samples: Sample[] = [];
    const watched = new WeakSet<HTMLMediaElement>();
    const pauses: number[] = [];
    (window as ProbeWindow).rawPauses = pauses;
    (window as ProbeWindow).mediaSamples = samples;
    const observe = (el: HTMLMediaElement) => {
      if (!el.paused && el.currentTime > 0 && samples.length < 3000) {
        samples.push({
          time: el.currentTime,
          clock:
            document.querySelector(".stage-frame-player .sys-player-now")
              ?.textContent ?? "",
        });
      }
      if (samples.length < 3000) requestAnimationFrame(() => observe(el));
    };
    HTMLMediaElement.prototype.pause = new Proxy(
      HTMLMediaElement.prototype.pause,
      {
        apply(pause, element: HTMLMediaElement, args: []) {
          if (watched.has(element) && !element.paused) {
            pauses.push(element.currentTime);
          }
          return Reflect.apply(pause, element, args);
        },
      },
    );
    HTMLMediaElement.prototype.play = new Proxy(
      HTMLMediaElement.prototype.play,
      {
        apply(play, element: HTMLMediaElement, args: []) {
          const url = new URL(element.currentSrc || element.src, location.href);
          if (
            url.searchParams.get("kind") === "raw" &&
            url.searchParams.get("track_id") === "host" &&
            !url.searchParams.has("source_id") &&
            !watched.has(element)
          ) {
            watched.add(element);
            requestAnimationFrame(() => observe(element));
          }
          return Reflect.apply(play, element, args);
        },
      },
    );
  });
}

test("keeps the Original timeline clock at the join while source audio plays through a timing skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await playButton(page).click();
      const samples = () =>
        page.evaluate(() => (window as ProbeWindow).mediaSamples ?? []);
      await expect
        .poll(async () => (await samples()).some((s) => s.time > 3))
        .toBe(true);
      await page.getByRole("button", { name: "Pause" }).click();
      const all = await samples();
      // Ignore the edges, where the rendered clock may be one frame behind the element.
      const skipped = all.filter(
        (sample) => sample.time > 2.15 && sample.time < 2.55,
      );
      expect(skipped.length).toBeGreaterThan(0);
      expect([...new Set(skipped.map((sample) => sample.clock))]).toEqual([
        "00:01.000",
      ]);
      expect(
        all.some((sample) => sample.time > 2.9 && sample.clock > "00:01.000"),
      ).toBe(true);
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 1),
  );
});

function timedProject(prefix: string, sourceStart: number) {
  const created = createScriptRecordingIdentityProject(prefix);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  const at = sourceStart + 1;
  project.timeline.clips = [
    {
      id: "timed",
      track_id: "host",
      source_start: sourceStart,
      source_end: 8,
      timeline_start: 0,
      timing: {
        steps: [
          { at, delta_sec: -0.75, quiet: { start_s: at, end_s: at + 0.75 } },
        ],
      },
    },
  ];
  project.timeline.duration_sec = 8 - sourceStart - 0.75;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  return created;
}

test("Original Hear plays the selected clip to its mapped endpoint across a skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await observeOriginal(page);
      await openProject(page, projectPath);
      await setAudition(page, "raw");
      await page.locator('[data-clip-id="timed"] .clip-hit').click();
      await page.keyboard.press("Shift+Space");
      const pauses = () =>
        page.evaluate(() => (window as ProbeWindow).rawPauses ?? []);
      await expect.poll(async () => (await pauses()).length).toBeGreaterThan(0);
      const [firstPause] = await pauses();
      // Read the source clock before the UI settles at the requested end.
      expect(firstPause).toBeGreaterThan(7.9);
      expect(firstPause).toBeLessThan(8.08);
      await expect(
        page.locator(".stage-frame-player .sys-player-now"),
      ).toHaveText("00:02.250");
    },
    switchE2eProject,
    (prefix) => timedProject(prefix, 5),
  );
});

import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { playButton } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openProject, setAudition } from "./stageNav";

type Sample = { time: number; clock: string };
type ProbeWindow = Window & { mediaSamples?: Sample[] };

test("keeps the Original timeline clock at the join while source audio plays through a timing skip", async ({
  page,
}) => {
  await withShareableProject(
    async (projectPath) => {
      await page.addInitScript(() => {
        const samples: Sample[] = [];
        const watched = new WeakSet<HTMLMediaElement>();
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
        HTMLMediaElement.prototype.play = new Proxy(
          HTMLMediaElement.prototype.play,
          {
            apply(play, element: HTMLMediaElement, args: []) {
              const url = new URL(
                element.currentSrc || element.src,
                location.href,
              );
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
    (prefix) => {
      const created = createScriptRecordingIdentityProject(prefix);
      const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
      project.timeline.clips = [
        {
          id: "timed",
          track_id: "host",
          source_start: 1,
          source_end: 8,
          timeline_start: 0,
          timing: {
            steps: [
              { at: 2, delta_sec: -0.75, quiet: { start_s: 2, end_s: 2.75 } },
            ],
          },
        },
      ];
      project.timeline.duration_sec = 6.25;
      fs.writeFileSync(created.projectPath, JSON.stringify(project));
      return created;
    },
  );
});

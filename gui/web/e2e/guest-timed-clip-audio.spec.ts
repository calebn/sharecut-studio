import fs from "node:fs";
import { expect, test } from "@playwright/test";
import { playButton } from "./playback";
import { createScriptRecordingIdentityProject } from "./scriptRecordingIdentityProject";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import {
  installTransportProbe,
  lastLayout,
  loadedSegmentIds,
  type ProbeSegment,
  reachedPlaying,
  transportMessages,
} from "./transportProbe";
import { withBrowserPages } from "./twoBrowserPages";

const STEP_AT_SEC = 2;
const HOLE_SEC = 1.5;

function createTimedClipProject(prefix: string) {
  const created = createScriptRecordingIdentityProject(prefix);
  const project = JSON.parse(fs.readFileSync(created.projectPath, "utf8"));
  project.timeline.clips = [
    {
      id: "timed",
      track_id: "host",
      source_id: "primary",
      source_start: 0,
      source_end: 8,
      timeline_start: 0,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "fade",
      mute_regions: [],
      timing: {
        kind: "step",
        method: "bleed_lag",
        steps: [
          {
            at: STEP_AT_SEC,
            delta_sec: HOLE_SEC,
            quiet: { start_s: 1.5, end_s: 2.5 },
          },
        ],
      },
    },
  ];
  project.timeline.duration_sec = 8 + HOLE_SEC;
  fs.writeFileSync(created.projectPath, JSON.stringify(project));
  return created;
}

test("a guest hears a timed clip's second piece after its hole, not at the first piece's shift", async ({
  browser,
}) => {
  await withShareableProject(
    async (projectPath) =>
      withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
        await openHostShare(host!, projectPath);
        const token = await createReviewShare(host!, projectPath, "editor");
        const page = guest!;
        await installTransportProbe(page);

        await openGuestShare(page, token);
        await page
          .getByRole("button", { name: "Dismiss hint" })
          .click({ timeout: 1_000 })
          .catch(() => undefined);
        await playButton(page).click();

        const hostSegments = async () => {
          const { messages } = await transportMessages(page);
          return (
            lastLayout(messages).find((track) => track.id === "host")
              ?.segments ?? []
          );
        };
        await expect
          .poll(async () => (await hostSegments()).length)
          .toBeGreaterThan(0);

        const probe = await transportMessages(page);
        const sr = probe.sampleRate;
        const segments = await hostSegments();
        expect(segments, JSON.stringify(segments)).toHaveLength(2);
        const [first, second] = segments as [ProbeSegment, ProbeSegment];
        expect(Math.abs(first.startFrame)).toBeLessThanOrEqual(1);
        expect(Math.abs(first.endFrame - STEP_AT_SEC * sr)).toBeLessThanOrEqual(
          1,
        );
        expect(
          Math.abs(second.startFrame - (STEP_AT_SEC + HOLE_SEC) * sr),
        ).toBeLessThanOrEqual(1);
        expect(
          Math.abs(second.endFrame - (8 + HOLE_SEC) * sr),
        ).toBeLessThanOrEqual(1);
        expect(
          segments.filter(
            (s) =>
              s.startFrame > first.endFrame + 1 &&
              s.startFrame < second.startFrame - 1,
          ),
        ).toEqual([]);

        await expect
          .poll(async () => {
            const { messages } = await transportMessages(page);
            const loaded = loadedSegmentIds(messages);
            return segments.every((s) => loaded.has(s.id));
          })
          .toBe(true);
        await expect
          .poll(async () =>
            reachedPlaying((await transportMessages(page)).messages),
          )
          .toBe(true);
      }),
    switchE2eProject,
    createTimedClipProject,
  );
});

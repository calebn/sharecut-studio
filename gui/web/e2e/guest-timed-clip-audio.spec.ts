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
import { withBrowserPages } from "./twoBrowserPages";

const STEP_AT_SEC = 2;
const HOLE_SEC = 1.5;
const TOLERANCE_SEC = 0.01;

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

interface Start {
  when: number;
  offset: number;
  duration: number | undefined;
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
        await page.addInitScript(() => {
          const start = AudioBufferSourceNode.prototype.start;
          const scope = window as Window & { audioStarts?: Start[] };
          scope.audioStarts = [];
          AudioBufferSourceNode.prototype.start = function (...args) {
            scope.audioStarts?.push({
              when: args[0] ?? 0,
              offset: args[1] ?? 0,
              duration: args[2],
            });
            return start.apply(this, args);
          };
        });
        const starts = () =>
          page.evaluate(
            () => (window as Window & { audioStarts?: Start[] }).audioStarts,
          ) as Promise<Start[]>;

        await openGuestShare(page, token);
        await page
          .getByRole("button", { name: "Dismiss hint" })
          .click({ timeout: 1_000 })
          .catch(() => undefined);
        await playButton(page).click();

        const second = async () =>
          (await starts()).find(
            (s) => Math.abs(s.offset - STEP_AT_SEC) < TOLERANCE_SEC,
          );
        await expect
          .poll(async () => (await second()) !== undefined)
          .toBe(true);

        const all = await starts();
        const first = all.find((s) => s.offset < STEP_AT_SEC - TOLERANCE_SEC);
        expect(first, JSON.stringify(all)).toBeDefined();
        const later = (await second()) as Start;
        const shift = (s: Start) => s.when - s.offset;
        expect(shift(later) - shift(first as Start)).toBeCloseTo(HOLE_SEC, 2);
        const holeFrom = shift(first as Start) + STEP_AT_SEC;
        expect(
          all.filter(
            (s) =>
              s.when > holeFrom + TOLERANCE_SEC &&
              s.when < holeFrom + HOLE_SEC - TOLERANCE_SEC,
          ),
        ).toEqual([]);
      }),
    switchE2eProject,
    createTimedClipProject,
  );
});

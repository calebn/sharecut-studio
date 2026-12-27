import { readFile } from "node:fs/promises";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import {
  beepsIn,
  deviceClockSec,
  flashesIn,
  flashLagsMs,
  inShow,
  stubFlashAndBeep,
} from "../e2e/flashAndBeep";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
  ensureHostRecordCommand,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  recordParticipantId,
  startHostTake,
  stopHostTake,
  waitForSegmentsAcked,
} from "../e2e/recordRoom";
import {
  switchE2eProject,
  withShareableProject,
} from "../e2e/shareableProject";
import { openProject } from "../e2e/stageNav";
import { withBrowserPages } from "../e2e/twoBrowserPages";

// Lips and voice (#6040): each page's camera flashes when its microphone beeps,
// and on the timeline each flash has to be at its beep, for the host and a guest
// and on both sides of a pause.

const HOST = "p_host";
/** People see more than 50 ms. A camera of 30 pictures a second can show a flash most of one late. */
const MOST_OFF_MS = 70;
const STRETCH_SEC = 6;

type Project = {
  sources: {
    id: string;
    path: string;
    storage?: { quick_fp?: string } | null;
  }[];
  timeline: {
    clips: {
      track_id: string;
      source_id: string | null;
      timeline_start: number;
      source_start: number;
      source_end: number;
    }[];
    cameras?: {
      id: string;
      label: string;
      follows_track_id: string;
      media?: { sync?: { method: string; offset_sec: number }[] }[];
    }[];
  };
};

type CameraTimeline = {
  camera_id: string;
  files: string[];
  spans: [number, number, number, number, number][];
};

const readProject = async (projectPath: string): Promise<Project> =>
  JSON.parse(await readFile(projectPath, "utf8")) as Project;

async function turnOnCamera(page: Page) {
  await page.getByRole("button", { name: "Enable camera" }).click();
  await expect(page.getByText("Camera ready")).toBeVisible();
}

/** Wait until the devices of every page have gone on for a stretch. */
async function recordStretch(pages: readonly Page[]) {
  for (const page of pages) {
    const from = await deviceClockSec(page);
    await expect
      .poll(async () => (await deviceClockSec(page)) - from, {
        timeout: 60_000,
      })
      .toBeGreaterThan(STRETCH_SEC);
  }
}

/** By how much each flash of each camera misses its beep on the timeline. */
async function measured(host: Page, projectPath: string) {
  const project = await readProject(projectPath);
  const res = await host.request.get("/api/video/timeline", {
    params: { path: projectPath },
  });
  expect(res.ok()).toBe(true);
  const { cameras } = (await res.json()) as { cameras: CameraTimeline[] };
  const fileOf = (source: Project["sources"][number] | undefined) => {
    if (!source) throw new Error("a landed source is not in the project");
    return path.resolve(path.dirname(projectPath), source.path);
  };

  const found = [];
  for (const camera of project.timeline.cameras ?? []) {
    const beeps: number[] = [];
    for (const clip of project.timeline.clips) {
      if (clip.track_id !== camera.follows_track_id) continue;
      const source = project.sources.find((s) => s.id === clip.source_id);
      const { timeline_start: start, source_start: fileSec } = clip;
      const end = start + clip.source_end - fileSec;
      const heard = await beepsIn(fileOf(source));
      beeps.push(...inShow(heard, { start, end, fileSec, rate: 1 }));
    }
    const shown = cameras.find((row) => row.camera_id === camera.id);
    const lags: number[][] = [];
    for (const [start, end, index, fileSec, rate] of shown?.spans ?? []) {
      const source = project.sources.find(
        (s) => s.storage?.quick_fp === shown?.files[index],
      );
      // A flash at an edge can have lost its beep to the cut.
      const flashes = inShow(
        await flashesIn(fileOf(source)),
        { start, end, fileSec, rate },
        0.25,
      );
      lags.push(flashLagsMs(flashes, beeps));
    }
    found.push({
      camera: camera.label,
      sync: camera.media?.map((media) => media.sync?.[0] ?? null),
      beeps: beeps.length,
      lags,
    });
  }
  return found;
}

test("every flash of a recorded camera is at its beep on the timeline", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
      const [host, guest] = pages as [Page, Page];
      for (const page of [host, guest]) {
        await markSharecutE2e(page);
        await stubFlashAndBeep(page);
      }
      await openProject(host, projectPath, { query: "&e2e=1" });
      await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
      const room = await createRecordRoom(host, projectPath, undefined, {
        withVideo: true,
      });
      const roomDlg = await openHostRecordRoom(host);
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");
      await turnOnCamera(host);
      await turnOnCamera(guest);

      await startHostTake(host, roomDlg, projectPath);
      await recordStretch([host, guest]);
      await ensureHostRecordCommand(host, projectPath, "Pause", "paused");
      await ensureHostRecordCommand(host, projectPath, "Resume", "recording");
      await recordStretch([host, guest]);
      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [HOST, guestId], {
        timeout: 90_000,
      });
      const pieces = async () => {
        const { timeline } = await readProject(projectPath);
        return (timeline.cameras ?? []).map((c) => c.media?.length ?? 0);
      };
      await expect.poll(pieces, { timeout: 180_000 }).toEqual([2, 2]);

      const found = await measured(host, projectPath);
      const numbers = `flashes after their beeps, in ms: ${JSON.stringify(found)}`;
      for (const { lags } of found) {
        expect(lags.length, numbers).toBeGreaterThanOrEqual(2);
        for (const stretch of lags) {
          expect(stretch.length, numbers).toBeGreaterThanOrEqual(2);
          expect(
            Math.max(...stretch.map(Math.abs)),
            numbers,
          ).toBeLessThanOrEqual(MOST_OFF_MS);
        }
      }
      expect(
        found.flatMap(({ sync }) => sync?.map((row) => row?.method)),
        numbers,
      ).toEqual(["audio", "audio", "audio", "audio"]);
    });
  }, switchE2eProject);
});

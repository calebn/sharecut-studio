import { readFile } from "node:fs/promises";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import {
  beepsIn,
  deviceClockSec,
  flashesIn,
  flashLagsMs,
  inShow,
  lengthAndSound,
  ownBeepsIn,
  shareWithin,
  stubFlashAndBeep,
} from "../e2e/flashAndBeep";
import { logRecorders, recorderStoryOf } from "../e2e/recorderLog";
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
/**
 * How far the beeps in a camera's file may be from the same beeps in the recording: this is what
 * Studio does with the file, whatever the camera was late by. It is the same sound, so only the
 * encoder's own delay (6.5 ms) and the browser's uneven stamps are left. A beep or so of a file
 * may be further, since an overloaded computer can lose some sound close to an end, where nothing
 * tells.
 */
const SOUND_OFF_MS = 20;
const SOUND_SHARE = 0.75;
/**
 * How long before and after its beep a flash may come. Most of it is this test's camera, a canvas:
 * it is painted every 8 ms, drawn every 17 ms and gives a picture every 33 ms, all of which makes it
 * late. Early it can only be by what the browser's file takes off: its first sound and its first
 * picture start at the same moment, though they can be a picture (33 ms) apart. The file goes by its
 * sound, which may be off itself. Nobody sees a picture that is less than 125 ms early.
 */
const FLASH_EARLY_MS = 33 + SOUND_OFF_MS;
const FLASH_LATE_MS = 100;
/** A flash at an edge of a stretch can have lost its beep to the cut. */
const EDGE_SEC = 0.25;
const ONE_CLOCK_PPM = 300;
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
      media?: {
        source_id: string;
        /** What landing wrote down, as JSON. */
        label?: string | null;
        sync?: { method: string; drift_ppm?: number }[];
      }[];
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

const fileOf = (
  projectPath: string,
  source: Project["sources"][number] | undefined,
) => {
  if (!source) throw new Error("a landed source is not in the project");
  return path.resolve(path.dirname(projectPath), source.path);
};

/** What the files of each camera are, and what each page did to make them. */
async function howFilesCame(projectPath: string, pages: readonly Page[]) {
  const { sources, timeline } = await readProject(projectPath);
  const cameras = [];
  for (const { label, media = [] } of timeline.cameras ?? []) {
    const files = [];
    for (const row of media) {
      const source = sources.find((s) => s.id === row.source_id);
      const landed = JSON.parse(row.label ?? "{}") as {
        start_session_sec?: number;
      };
      files.push({
        startSec: landed.start_session_sec,
        ...(await lengthAndSound(fileOf(projectPath, source))),
      });
    }
    cameras.push({ camera: label, files });
  }
  const recorders = await Promise.all(pages.map(recorderStoryOf));
  return JSON.stringify({ cameras, recorders }, null, 2);
}

/** By how much each flash and beep of each camera file misses its beep on the timeline. */
async function measured(host: Page, projectPath: string) {
  const project = await readProject(projectPath);
  const res = await host.request.get("/api/video/timeline", {
    params: { path: projectPath },
  });
  expect(res.ok()).toBe(true);
  const { cameras } = (await res.json()) as { cameras: CameraTimeline[] };
  const found = [];
  for (const camera of project.timeline.cameras ?? []) {
    const beeps: number[] = [];
    for (const clip of project.timeline.clips) {
      if (clip.track_id !== camera.follows_track_id) continue;
      const source = project.sources.find((s) => s.id === clip.source_id);
      const { timeline_start: start, source_start: fileSec } = clip;
      const end = start + clip.source_end - fileSec;
      const heard = await beepsIn(fileOf(projectPath, source));
      beeps.push(...inShow(heard, { start, end, fileSec, rate: 1 }));
    }
    const shown = cameras.find((row) => row.camera_id === camera.id);
    const files = await Promise.all(
      (shown?.files ?? []).map(async (quickFp) => {
        const file = fileOf(
          projectPath,
          project.sources.find((s) => s.storage?.quick_fp === quickFp),
        );
        return { flashes: await flashesIn(file), ...(await ownBeepsIn(file)) };
      }),
    );
    found.push({
      camera: camera.label,
      sync: camera.media?.map((media) => media.sync),
      headers: files.map((file) => file.header),
      stretches: (shown?.spans ?? []).map(
        ([start, end, index, fileSec, rate]) => {
          const file = files[index];
          const stretch = { start, end, fileSec, rate };
          const lags = (atSec: readonly number[] = []) =>
            flashLagsMs(inShow(atSec, stretch, EDGE_SEC), beeps);
          return {
            ...stretch,
            file: index,
            beeps: beeps.filter((sec) => sec >= start && sec < end).length,
            flashes: lags(file?.flashes),
            sound: lags(file?.beeps),
          };
        },
      ),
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
        await logRecorders(page);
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
      try {
        await expect.poll(pieces, { timeout: 180_000 }).toEqual([2, 2]);
      } catch (cause) {
        const how = await howFilesCame(projectPath, [host, guest]);
        throw new Error(`each camera should have two files:\n${how}`, {
          cause,
        });
      }

      const found = await measured(host, projectPath);
      const numbers = `flashes and own sound after the beeps, in ms: ${JSON.stringify(found)}`;
      const how = await howFilesCame(projectPath, [host, guest]);
      process.stdout.write(`${numbers}\n${how}\n`);
      for (const { stretches } of found) {
        // The first file goes on for a moment after the pause, and lost sound cuts a file into
        // several stretches, so each file is judged as a whole.
        for (const file of [0, 1]) {
          const own = stretches.filter((stretch) => stretch.file === file);
          const flashes = own.flatMap((stretch) => stretch.flashes);
          const sound = own.flatMap((stretch) => stretch.sound);
          expect(sound.length, numbers).toBeGreaterThanOrEqual(2);
          expect(
            shareWithin(sound, -SOUND_OFF_MS, SOUND_OFF_MS),
            numbers,
          ).toBeGreaterThanOrEqual(SOUND_SHARE);
          expect(flashes.length, numbers).toBeGreaterThanOrEqual(2);
          expect(
            shareWithin(flashes, -FLASH_EARLY_MS, FLASH_LATE_MS),
            numbers,
          ).toBe(1);
        }
      }
      const first = found.flatMap(({ sync }) => sync?.map((rows) => rows?.[0]));
      expect(
        first.map((row) => row?.method),
        numbers,
      ).toEqual(["audio", "audio", "audio", "audio"]);
      // Both sounds of a page go by one clock.
      for (const row of first) {
        expect(Math.abs(row?.drift_ppm ?? 0), numbers).toBeLessThan(
          ONE_CLOCK_PPM,
        );
      }
    });
  }, switchE2eProject);
});

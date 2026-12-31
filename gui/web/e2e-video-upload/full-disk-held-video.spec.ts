import { createHash } from "node:crypto";
import { readdir, readFile } from "node:fs/promises";
import path from "node:path";
import { expect, type Page, test } from "@playwright/test";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
  E2E_AUDIO_RESERVE_BYTES,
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
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";

// A guest's device fills up in a long take while the host's computer holds the
// earlier parts of their video (#6521). The disk is stood in for by refusing
// the video writer's writes past a size, in the way Chrome refuses one on a
// full disk (the write returns a huge number instead of its length); freeing a
// video file makes room again. The browser's own quota override can't stage
// this: Chrome takes room for a file in large steps, so audio's next write
// fails first, takes its reserve, and video stops as it does on any full disk
// (`full-disk.spec.ts`).

const ROTATE_SEC = 6;
/** Room for a few more seconds of video once the disk is nearly full. */
const ROOM_LEFT_BYTES = 20 * 1024 * 1024;
const VIDEO_STOPPED = /^Stopped video to protect your audio recording/;
const VIDEO_NOT_SAVED = /This device couldn't save your video/;
/** Holds the number of bytes all video files may take, once there is a limit. */
const LIMIT_FILE = "e2e-video-limit";
const REFUSALS = "e2e-video-refused";

/** Runs in the writer's worker, ahead of its own code. */
const FULL_DISK = `
  const videoBytes = async (dir) => {
    let total = 0;
    for await (const [name, handle] of dir.entries()) {
      try {
        if (handle.kind === "directory") total += await videoBytes(handle);
        else if (/^video-\\d+\\.mp4$/.test(name)) total += (await handle.getFile()).size;
      } catch {}
    }
    return total;
  };
  const openSync = FileSystemFileHandle.prototype.createSyncAccessHandle;
  FileSystemFileHandle.prototype.createSyncAccessHandle = async function (...args) {
    const access = await openSync.apply(this, args);
    if (!/^video-\\d+\\.mp4$/.test(this.name)) return access;
    const write = access.write.bind(access);
    access.write = async (bytes, options) => {
      const root = await navigator.storage.getDirectory();
      let limit = Infinity;
      try {
        const file = await root.getFileHandle("${LIMIT_FILE}");
        limit = Number(await (await file.getFile()).text());
      } catch {}
      const grows = Math.max(0, options.at + bytes.byteLength - access.getSize());
      if ((await videoBytes(root)) + grows > limit) {
        new BroadcastChannel("${REFUSALS}").postMessage(null);
        return 4294967288;
      }
      return write(bytes, options);
    };
    return access;
  };
`;

type Row = {
  segment_index: number;
  state: string;
  on_host: boolean;
  file_sha256: string;
  byte_length: number;
};

type Removal = { segment: number; row: Row | null };

type Probe = Window & {
  __videoRows?: Row[];
  __videoRemovals?: Removal[];
  __videoRefusals?: number;
  __videoAuth?: { participant: string; lease: string };
};

/** Notes each video file the page removes, with what the host had just said. */
async function installProbe(guest: Page, relayed: boolean) {
  await guest.context().route("**/syncWriter.worker-*.js", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      body: `${FULL_DISK}\n${await response.text()}`,
    });
  });
  await guest.addInitScript(
    ({ rotateSec, relayed, refusals }) => {
      const probe = window as unknown as Probe;
      Object.assign(window, { __SHARECUT_E2E_VIDEO_ROTATE_SEC: rotateSec });
      probe.__videoRemovals = [];
      probe.__videoRefusals = 0;
      new BroadcastChannel(refusals).onmessage = () => {
        probe.__videoRefusals = (probe.__videoRefusals ?? 0) + 1;
      };
      // A real camera's video is many times the size of the audio. The fake one
      // compresses to less than it, so the camera films noise instead.
      const media = navigator.mediaDevices;
      const open = media.getUserMedia.bind(media);
      media.getUserMedia = async (constraints) => {
        const stream = await open(constraints);
        if (!constraints?.video) return stream;
        const frames = Array.from({ length: 8 }, () => {
          const frame = document.createElement("canvas");
          frame.width = 1280;
          frame.height = 720;
          const context = frame.getContext("2d")!;
          const image = context.createImageData(1280, 720);
          const words = new Uint32Array(image.data.buffer);
          for (let at = 0; at < words.length; at += 1) {
            words[at] = (Math.random() * 0xffffffff) | 0xff000000;
          }
          context.putImageData(image, 0, 0);
          return frame;
        });
        const canvas = document.createElement("canvas");
        canvas.width = 1280;
        canvas.height = 720;
        const context = canvas.getContext("2d")!;
        let next = 0;
        context.drawImage(frames[0]!, 0, 0);
        setInterval(() => {
          next = (next + 1) % frames.length;
          context.drawImage(frames[next]!, 0, 0);
        }, 33);
        for (const track of stream.getVideoTracks()) track.stop();
        return new MediaStream([
          ...stream.getAudioTracks(),
          ...canvas.captureStream(30).getVideoTracks(),
        ]);
      };
      const remove = FileSystemDirectoryHandle.prototype.removeEntry;
      FileSystemDirectoryHandle.prototype.removeEntry = function (
        name,
        options,
      ) {
        const video = /^video-(\d+)\.mp4$/.exec(name);
        if (video) {
          const segment = Number(video[1]);
          probe.__videoRemovals?.push({
            segment,
            row:
              probe.__videoRows?.find((r) => r.segment_index === segment) ??
              null,
          });
        }
        return remove.call(this, name, options);
      };
      const real = window.fetch.bind(window);
      window.fetch = (input, init) => {
        const request = input instanceof Request ? input : null;
        const url = new URL(
          input instanceof Request ? input.url : input,
          location.href,
        );
        if (
          url.origin !== location.origin ||
          !url.pathname.includes("/video/segments")
        ) {
          return real(input, init);
        }
        const headers = new Headers(init?.headers ?? request?.headers);
        const participant = headers.get("X-Record-Participant");
        const lease = headers.get("X-Record-Lease");
        if (participant && lease) {
          probe.__videoAuth = { participant, lease };
        }
        // As through the relay, where the guest's video goes to the bucket.
        if (relayed) headers.set("X-ShareCut-Relayed", "1");
        return real(input, { ...init, headers }).then(async (response) => {
          if (url.pathname.endsWith("/video/segments") && response.ok) {
            probe.__videoRows = (await response.clone().json()).segments;
          }
          return response;
        });
      };
    },
    { rotateSec: ROTATE_SEC, relayed, refusals: REFUSALS },
  );
}

/** Each part's size on the device and the digest its record holds. */
function deviceParts(guest: Page, folder: readonly string[]) {
  return guest.evaluate(async (names) => {
    const parts: Record<number, { bytes: number | null; sha256: string }> = {};
    try {
      let dir = await navigator.storage.getDirectory();
      for (const name of names) dir = await dir.getDirectoryHandle(name);
      const sizes = new Map<number, number>();
      const digests = new Map<number, string>();
      for await (const [name, handle] of dir.entries()) {
        const match = /^video-(\d+)\.(mp4|json)$/.exec(name);
        if (!match) continue;
        const file = await (handle as FileSystemFileHandle).getFile();
        if (match[2] === "mp4") sizes.set(Number(match[1]), file.size);
        else {
          const record = JSON.parse(await file.text());
          digests.set(Number(match[1]), record.sha256 ?? "");
        }
      }
      for (const index of new Set([...sizes.keys(), ...digests.keys()])) {
        parts[index] = {
          bytes: sizes.get(index) ?? null,
          sha256: digests.get(index) ?? "",
        };
      }
    } catch {
      // No take yet, or a record that was being written.
    }
    return parts;
  }, folder);
}

async function hostRows(
  host: Page,
  guest: Page,
  token: string,
): Promise<Row[]> {
  const auth = await guest.evaluate(
    () => (window as unknown as Probe).__videoAuth,
  );
  if (!auth) return [];
  const res = await host.request.get(`/api/rec/${token}/video/segments`, {
    headers: {
      "X-Record-Participant": auth.participant,
      "X-Record-Lease": auth.lease,
    },
  });
  if (!res.ok()) return [];
  return ((await res.json()) as { segments: Row[] }).segments;
}

/** Sizes of the files that hold room for audio. */
async function reserveSizes(guest: Page): Promise<number[]> {
  return guest.evaluate(async (rootName) => {
    const sizes: number[] = [];
    try {
      const root = await navigator.storage.getDirectory();
      const dir = await root.getDirectoryHandle(rootName);
      for await (const [name, handle] of dir.entries()) {
        if (!name.startsWith(".audio-reserve-")) continue;
        const file = await (handle as FileSystemFileHandle).getFile();
        sizes.push(file.size);
      }
    } catch {
      // No recordings yet, or the file went while it was read.
    }
    return sizes;
  }, KEEPER_OPFS_ROOT);
}

const removals = (guest: Page) =>
  guest.evaluate(() => (window as unknown as Probe).__videoRemovals ?? []);

/** Leaves video this much more than what its files take now. */
async function nearlyFill(guest: Page, folder: readonly string[]) {
  const used = Object.values(await deviceParts(guest, folder)).reduce(
    (total, part) => total + (part.bytes ?? 0),
    0,
  );
  await guest.evaluate(
    async ({ name, limit }) => {
      const root = await navigator.storage.getDirectory();
      const file = await root.getFileHandle(name, { create: true });
      const out = await file.createWritable();
      await out.write(limit);
      await out.close();
    },
    { name: LIMIT_FILE, limit: String(used + ROOM_LEFT_BYTES) },
  );
}

const refusals = (guest: Page) =>
  guest.evaluate(() => (window as unknown as Probe).__videoRefusals ?? 0);

async function savedDigests(projectPath: string): Promise<Set<string>> {
  const root = path.join(path.dirname(projectPath), "media", "video_segments");
  const found = new Set<string>();
  for (const name of await readdir(root, { recursive: true })) {
    if (!name.endsWith(".mp4")) continue;
    const bytes = await readFile(path.join(root, name));
    found.add(createHash("sha256").update(bytes).digest("hex"));
  }
  return found;
}

for (const [way, relayed] of [
  ["straight to the host", false],
  ["through a bucket", true],
] as const) {
  test(`a full device frees only parts the host saved, and its video goes on (${way})`, async ({
    browser,
  }) => {
    test.setTimeout(600_000);
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(browser, [LAPTOP, LAPTOP], async (pages) => {
        const [host, guest] = pages as [Page, Page];
        await markSharecutE2e(host);
        await openProject(host, projectPath, { query: "&e2e=1" });
        await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
        const room = await createRecordRoom(host, projectPath, undefined, {
          withVideo: true,
        });
        const roomDlg = await openHostRecordRoom(host);

        await markSharecutE2e(guest);
        await installProbe(guest, relayed);
        await joinAsGuest(guest, room.guest.token, "Ava");
        const guestId = await recordParticipantId(host, projectPath, "Ava");
        const folder = [KEEPER_OPFS_ROOT, room.session_id, "0", guestId];

        await guest.getByRole("button", { name: "Enable camera" }).click();
        await expect
          .poll(() => reserveSizes(guest), { timeout: 30_000 })
          .toEqual([E2E_AUDIO_RESERVE_BYTES]);
        await startHostTake(host, roomDlg, projectPath);
        await expect
          .poll(
            async () =>
              (await hostRows(host, guest, room.guest.token)).filter(
                (row) => row.on_host,
              ).length,
            { timeout: 120_000, intervals: [2_000] },
          )
          .toBeGreaterThanOrEqual(4);
        // With room to spare, the device keeps everything.
        expect(await removals(guest)).toEqual([]);
        const newestBefore = Math.max(
          ...Object.keys(await deviceParts(guest, folder)).map(Number),
        );
        await nearlyFill(guest, folder);

        await expect
          .poll(async () => (await removals(guest)).length, {
            timeout: 120_000,
            intervals: [2_000],
          })
          .toBeGreaterThanOrEqual(3);
        await expect
          .poll(
            async () =>
              Math.max(
                ...Object.keys(await deviceParts(guest, folder)).map(Number),
              ),
            { timeout: 120_000, intervals: [2_000] },
          )
          .toBeGreaterThanOrEqual(newestBefore + 6);
        expect(await refusals(guest)).toBeGreaterThanOrEqual(3);
        // Audio never needed the room kept for it.
        expect(await reserveSizes(guest)).toEqual([E2E_AUDIO_RESERVE_BYTES]);
        await expect(guest.getByText(VIDEO_STOPPED)).toHaveCount(0);
        await expect(guest.getByText(VIDEO_NOT_SAVED)).toHaveCount(0);

        const inTake = await removals(guest);
        for (const { segment, row } of inTake) {
          expect(row, `part ${String(segment)}`).toMatchObject({
            on_host: true,
          });
          expect(row!.state).toBe("staged");
        }
        const order = inTake.map(({ segment }) => segment);
        expect(order).toEqual(order.map((_, index) => index));

        await stopHostTake(host, roomDlg, projectPath);
        await waitForSegmentsAcked(host, projectPath, [guestId], {
          timeout: 120_000,
        });
        await expect
          .poll(
            async () => [
              ...new Set(
                (await hostRows(host, guest, room.guest.token)).map(
                  (row) => row.state,
                ),
              ),
            ],
            { timeout: 240_000, intervals: [2_000] },
          )
          .toEqual(["landed"]);

        const rows = await hostRows(host, guest, room.guest.token);
        const parts = await deviceParts(guest, folder);
        const saved = await savedDigests(projectPath);
        // Every part the device recorded is on the host, byte for byte.
        expect(
          rows.map((row) => row.segment_index).sort((a, b) => a - b),
        ).toEqual(Object.keys(parts).map(Number));
        for (const row of rows) {
          expect(row.file_sha256).toBe(parts[row.segment_index]!.sha256);
          expect(saved.has(row.file_sha256)).toBe(true);
        }
        console.log(
          `${way}: ${String(rows.length)} parts landed, ${String(inTake.length)} freed in the take`,
        );
      });
    }, switchE2eProject);
  });
}

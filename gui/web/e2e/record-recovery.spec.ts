import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import path from "node:path";
import { type Browser, expect, type Page, test } from "@playwright/test";
import { PCM_WAV_HEADER_BYTES, pcmWavHeader } from "../src/audio/wavHeader";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";
import { KEEPER_CHANNELS, KEEPER_SAMPLE_RATE } from "../src/record/keeper/pcm";
import {
  videoSegmentFileName,
  videoSegmentLockName,
} from "../src/record/keeper/videoKeeperWriterHelpers";
import {
  parseVideoSegmentRecord,
  videoSegmentRecordName,
} from "../src/record/keeper/videoSegmentRecord";
import { RECORD_UPLOAD_PART_PCM_BYTES } from "../src/record/upload/chunker";
import { expectReadingSurfaceAxeClean } from "./axe";
import {
  keeperSegmentWavBytes,
  ONE_SECOND_KEEPER_WAV_BYTES,
} from "./keeperOpfs";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import { LAPTOP, withLiveTake } from "./recordLiveTake";
import { ensureHostRecordCommand } from "./recordRoom";
import { setRootFontSize } from "./rootFontSize";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

const REPO_ROOT = path.resolve(import.meta.dirname, "../../..");
const RELAY_STATIC_DIR = path.join(REPO_ROOT, "src/podcast_relay/static");

function buildOfflineRelayHtml(): string {
  const brandCss = readFileSync(
    path.join(RELAY_STATIC_DIR, "brand-tokens.css"),
    "utf8",
  );
  const offlineCss = readFileSync(
    path.join(RELAY_STATIC_DIR, "offline.css"),
    "utf8",
  );
  const htmlTemplate = readFileSync(
    path.join(RELAY_STATIC_DIR, "offline.html"),
    "utf8",
  );
  return htmlTemplate
    .replace("__TITLE__", "Studio not open yet")
    .replace("__CSS__", `${brandCss}\n${offlineCss}`)
    .replace("__HEADING__", "Studio not open yet")
    .replace(
      "__BODY__",
      "<p>The host isn't connected. Keep this link; try again when they are online.</p>\n" +
        '<section id="offline-recovery" class="offline-recovery" hidden></section>',
    )
    .replace(
      "__SCRIPT__",
      '<script src="/api/relay/offline-record.js" defer></script>',
    );
}

function readOfflineRelayScript(): string {
  return [
    "(() => {",
    ...["offline-sha256.js", "offline-record.js"].map((name) =>
      readFileSync(path.join(RELAY_STATIC_DIR, name), "utf8"),
    ),
    "})();",
  ].join("\n");
}

async function seedOpfsKeeper(
  page: Page,
  opts: {
    sessionId: string;
    takeIndex: number;
    participantId: string;
    segmentIndex: number;
    pcmBytes: number;
    sampleMarker?: number;
    provisionalName?: boolean;
  },
): Promise<{ byteLength: number; fileSha256: string; modified: string }> {
  const header = Array.from(
    pcmWavHeader(opts.pcmBytes, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS),
  );
  return page.evaluate(
    async ({ rootName, headerBytes, ...o }) => {
      const root = await navigator.storage.getDirectory();
      let dir = await root.getDirectoryHandle(rootName, { create: true });
      for (const part of [o.sessionId, String(o.takeIndex), o.participantId]) {
        dir = await dir.getDirectoryHandle(part, { create: true });
      }
      const wavBytes = new Uint8Array(headerBytes.length + o.pcmBytes);
      wavBytes.set(headerBytes, 0);
      for (let i = headerBytes.length; i < wavBytes.length; i += 4096) {
        wavBytes[i] = o.sampleMarker ?? 17;
      }
      const extension = o.provisionalName ? "pending" : "wav";
      const wavHandle = await dir.getFileHandle(
        `${o.segmentIndex}.${extension}`,
        {
          create: true,
        },
      );
      const wavStream = await wavHandle.createWritable();
      await wavStream.write(wavBytes);
      await wavStream.close();

      const digestBuf = await crypto.subtle.digest("SHA-256", wavBytes);
      const fileSha256 = Array.from(new Uint8Array(digestBuf))
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("");

      const meta = {
        sessionId: o.sessionId,
        takeIndex: o.takeIndex,
        participantId: o.participantId,
        segmentIndex: o.segmentIndex,
        sampleRate: 48000,
        joinOffsetMs: 0,
        samplesWritten: Math.floor(o.pcmBytes / 2),
        complete: true,
        fileSha256,
        byteLength: wavBytes.byteLength,
      };
      const metaHandle = await dir.getFileHandle(`${o.segmentIndex}.json`, {
        create: true,
      });
      const metaStream = await metaHandle.createWritable();
      await metaStream.write(JSON.stringify(meta, null, 2));
      await metaStream.close();
      const file = await wavHandle.getFile();
      return {
        byteLength: wavBytes.byteLength,
        fileSha256,
        modified: new Date(file.lastModified).toLocaleString(undefined, {
          dateStyle: "medium",
          timeStyle: "medium",
        }),
      };
    },
    { rootName: KEEPER_OPFS_ROOT, headerBytes: header, ...opts },
  );
}

function recoveryBootstrapPayload(
  token: string,
  overrides: Record<string, unknown> = {},
) {
  return {
    mode: "record_recovery",
    kind: "record",
    token,
    role: "recovery",
    session_id: "sess-rec-1",
    participant_id: "p_guest",
    participant_name: "Ava",
    capabilities: ["recover"],
    episode: { name: "Recovery Episode" },
    build: { capture: false, monitor: false, upload: true },
    takes: [{ take_index: 0, recording_ms: 30_667, stopped_wall_ms: 1000 }],
    uploads: { session_id: "sess-rec-1", segments: [] },
    expires_at: "2026-12-11T00:00:00Z",
    ...overrides,
  };
}

test.describe("guest post-session recovery UX", () => {
  test("Stop/Leave prompts with unsent segments dialog before leaving", async ({
    browser,
  }: {
    browser: Browser;
  }) => {
    test.setTimeout(180_000);
    await withLiveTake(browser, LAPTOP, async (take) => {
      const { guest, host, projectPath, guestKeeper } = take;
      // Block guest uploads so local OPFS segment remains unsent after Stop.
      await guest.route(/\/api\/rec\/[^/]+\/upload/, (route) =>
        route.abort("failed"),
      );
      await ensureHostRecordCommand(host, projectPath, "Stop", "stopped");
      await expect
        .poll(() => keeperSegmentWavBytes(guest, guestKeeper, 0), {
          timeout: 20_000,
        })
        .toBeGreaterThan(ONE_SECOND_KEEPER_WAV_BYTES);

      const leaveBtn = guest.getByRole("button", { name: "Leave room" });
      await expect(leaveBtn).not.toHaveAttribute("aria-disabled", "true", {
        timeout: 30_000,
      });
      await leaveBtn.click();

      const dialog = guest.getByRole("dialog", { name: "Recordings to send" });
      await expect(dialog).toBeVisible();
      await expect(
        dialog.getByText(
          "Part of your recording is still on this device. The host doesn’t have it yet.",
        ),
      ).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Finish sending" }),
      ).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Save a local copy" }),
      ).toBeVisible();
      await expect(
        dialog.getByRole("button", { name: "Leave and finish later" }),
      ).toBeVisible();

      // Finish sending closes the dialog and keeps the guest in the room.
      await dialog.getByRole("button", { name: "Finish sending" }).click();
      await expect(dialog).toBeHidden();
      await expect(leaveBtn).toBeVisible();

      // Leave and finish later proceeds to leave.
      await leaveBtn.click();
      await expect(dialog).toBeVisible();
      await dialog
        .getByRole("button", { name: "Leave and finish later" })
        .click();
      await expect(
        guest.getByRole("heading", {
          name: "Your recording didn't finish saving",
        }),
      ).toBeVisible();
    });
  });

  test("recovery link uploads from confirmed parts with Pause/Resume, Verifying -> Saved, zero WS/mic, and passes axe on desktop + phone", async ({
    page,
  }) => {
    const token = "rec-resume-e2e";
    await page.addInitScript(() => {
      const w = window as unknown as {
        __WS_OPENED?: number;
        __MIC_REQUESTED?: number;
      };
      w.__WS_OPENED = 0;
      w.__MIC_REQUESTED = 0;
      const OrigWs = window.WebSocket;
      window.WebSocket = new Proxy(OrigWs, {
        construct(target, args, newTarget) {
          w.__WS_OPENED = (w.__WS_OPENED ?? 0) + 1;
          return Reflect.construct(target, args, newTarget);
        },
      });
      if (navigator.mediaDevices) {
        const orig = navigator.mediaDevices.getUserMedia?.bind(
          navigator.mediaDevices,
        );
        navigator.mediaDevices.getUserMedia = (...args) => {
          w.__MIC_REQUESTED = (w.__MIC_REQUESTED ?? 0) + 1;
          return orig
            ? orig(...args)
            : Promise.reject(new Error("no mic in recovery"));
        };
      }
    });

    // Navigate once to origin to seed real OPFS WAV (2 parts: 30s + 64KB).
    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(recoveryBootstrapPayload(token)),
      }),
    );

    const ackedParts = new Set<number>([0]); // Part 0 already confirmed on host!
    const receivedParts: number[] = [];
    let fileAck = false;
    let holdPart1 = true;
    let holdVerify = true;
    let seeded = { byteLength: 0, fileSha256: "" };

    await page.route(new RegExp(`/api/rec/${token}/upload`), async (route) => {
      const req = route.request();
      expect(req.headers()["x-record-participant"]).toBe("p_guest");
      expect(req.headers()["x-record-lease"]).toBeUndefined();

      if (req.method() === "GET") {
        if (fileAck && holdVerify) {
          await new Promise((r) => setTimeout(r, 350));
          holdVerify = false;
        }
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            session_id: "sess-rec-1",
            segments: [
              {
                take_index: 0,
                segment_index: 0,
                participant_id: "p_guest",
                acked_parts: [...ackedParts].sort((a, b) => a - b),
                expected_parts: 2,
                file_ack: fileAck,
                landed: fileAck,
                land_failed: false,
                file_sha256: fileAck ? seeded.fileSha256 : null,
                byte_length: fileAck ? seeded.byteLength : null,
              },
            ],
          }),
        });
        return;
      }

      const url = new URL(req.url());
      if (url.pathname.endsWith("/upload/presign")) {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ mode: "relay" }),
        });
        return;
      }
      const partSeq = Number(url.searchParams.get("part_seq"));
      receivedParts.push(partSeq);

      if (partSeq === 1 && holdPart1) {
        // Keep part 1 in flight long enough for Pause to abort it.
        await new Promise((r) => setTimeout(r, 4000));
      }

      ackedParts.add(partSeq);
      if (url.searchParams.get("final") === "true") {
        fileAck = true;
      }
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          acked: true,
          take_index: 0,
          participant_id: "p_guest",
          segment_index: 0,
          part_seq: partSeq,
          file_ack: fileAck,
          landed: fileAck,
          land_failed: false,
        }),
      });
    });

    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/");
    seeded = await seedOpfsKeeper(page, {
      sessionId: "sess-rec-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      pcmBytes: RECORD_UPLOAD_PART_PCM_BYTES + 64_000,
    });

    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", { level: 1, name: "Recordings to send" }),
    ).toBeVisible();
    await expect(page.getByText(/Sending • 2\.7 of 2\.8 MB/)).toBeVisible();
    await expectReadingSurfaceAxeClean(page);

    // Pause aborts the in-flight part 1 cleanly.
    await page.getByRole("button", { name: "Pause" }).click();
    await expect(page.getByRole("button", { name: "Resume" })).toBeVisible();

    // Check axe on phone viewport too.
    await page.setViewportSize({ width: 390, height: 844 });
    await expectReadingSurfaceAxeClean(page);

    // Resume finishes part 1 without ever re-sending part 0, shows Verifying -> Saved to project.
    holdPart1 = false;
    await page.getByRole("button", { name: "Resume" }).click();
    await expect(page.locator(".sys-recovery-status")).toHaveText("Verifying", {
      timeout: 10_000,
    });
    await expect(
      page.getByRole("heading", { level: 1, name: "Saved to project" }),
    ).toBeVisible({ timeout: 15_000 });
    expect(receivedParts.every((seq) => seq === 1)).toBe(true);

    // Verify zero WebSockets opened and zero mic requests made.
    const counters = await page.evaluate(() => {
      const w = window as unknown as {
        __WS_OPENED?: number;
        __MIC_REQUESTED?: number;
      };
      return {
        ws: w.__WS_OPENED ?? 0,
        mic: w.__MIC_REQUESTED ?? 0,
      };
    });
    expect(counters).toEqual({ ws: 0, mic: 0 });
    await expectReadingSurfaceAxeClean(page);
  });

  test("host offline (503) shows Waiting for host to come online and auto-resumes when host returns", async ({
    page,
  }) => {
    const token = "rec-offline-e2e";
    let hostOnline = false;
    let uploaded = false;
    let seeded = { byteLength: 0, fileSha256: "" };

    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(
          recoveryBootstrapPayload(token, {
            takes: [
              { take_index: 0, recording_ms: 500, stopped_wall_ms: 1000 },
            ],
          }),
        ),
      }),
    );

    await page.route(new RegExp(`/api/rec/${token}/upload`), (route) => {
      if (!hostOnline) {
        return route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ detail: "host offline" }),
        });
      }
      const url = new URL(route.request().url());
      if (url.pathname.endsWith("/upload/presign")) {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({ mode: "relay" }),
        });
      }
      if (route.request().method() === "GET") {
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            session_id: "sess-rec-1",
            segments: uploaded
              ? [
                  {
                    take_index: 0,
                    segment_index: 0,
                    participant_id: "p_guest",
                    acked_parts: [0],
                    expected_parts: 1,
                    file_ack: true,
                    landed: true,
                    land_failed: false,
                    file_sha256: seeded.fileSha256,
                    byte_length: seeded.byteLength,
                  },
                ]
              : [],
          }),
        });
      }
      uploaded = true;
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          acked: true,
          take_index: 0,
          participant_id: "p_guest",
          segment_index: 0,
          part_seq: 0,
          file_ack: true,
          landed: true,
          land_failed: false,
        }),
      });
    });

    await page.goto("/");
    seeded = await seedOpfsKeeper(page, {
      sessionId: "sess-rec-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      pcmBytes: 48_000,
    });

    await page.goto(`/rec/${token}`);
    await expect(page.locator(".sys-recovery-status")).toHaveText(
      "Waiting for host to come online",
    );
    await expect(
      page.getByRole("button", { name: "Save a local copy" }),
    ).toBeVisible();

    hostOnline = true;
    await expect(
      page.getByRole("heading", { level: 1, name: "Saved to project" }),
    ).toBeVisible({ timeout: 15_000 });
  });

  test("wrong browser/profile with empty OPFS shows honest copy without saying deleted", async ({
    page,
  }) => {
    const token = "rec-empty-opfs-e2e";
    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(recoveryBootstrapPayload(token)),
      }),
    );
    await page.route(new RegExp(`/api/rec/${token}/upload`), (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({ session_id: "sess-rec-1", segments: [] }),
      }),
    );

    await page.goto(`/rec/${token}`);
    await expect(page.locator(".sys-recovery-status")).toHaveText(
      "We can't verify a recording on this device",
    );
    await expect(
      page.getByText(/browser and device you recorded on/i),
    ).toBeVisible();
    const text = (await page.locator("main").textContent()) ?? "";
    expect(text.toLowerCase()).not.toContain("deleted");
    await expectReadingSurfaceAxeClean(page);
  });

  test("recovery page offers a copy of unsent video without sending or changing it", async ({
    page,
  }) => {
    const token = "rec-video-copy-e2e";
    const videoRequests: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname.includes("/video/")) {
        videoRequests.push(request.url());
      }
    });
    let seeded = { byteLength: 0, fileSha256: "" };
    const acked = () => ({
      session_id: "sess-rec-1",
      segments: [
        {
          take_index: 0,
          segment_index: 0,
          participant_id: "p_guest",
          acked_parts: [0],
          expected_parts: 1,
          file_ack: true,
          landed: true,
          land_failed: false,
          file_sha256: seeded.fileSha256,
          byte_length: seeded.byteLength,
        },
      ],
    });
    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(
          recoveryBootstrapPayload(token, {
            takes: [
              { take_index: 0, recording_ms: 500, stopped_wall_ms: 1000 },
            ],
            uploads: acked(),
          }),
        ),
      }),
    );
    await page.route(new RegExp(`/api/rec/${token}/upload`), (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(acked()),
      }),
    );

    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    seeded = await seedOpfsKeeper(page, {
      sessionId: "sess-rec-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      pcmBytes: 48_000,
    });
    const names = ["video-0.mp4", "video-0.json"];
    const piece = { rootName: KEEPER_OPFS_ROOT, names };
    await page.evaluate(async ({ rootName, names }) => {
      let dir = await navigator.storage.getDirectory();
      for (const part of [rootName, "sess-rec-1", "0", "p_guest"]) {
        dir = await dir.getDirectoryHandle(part, { create: true });
      }
      const video = new Uint8Array(4096).map((_, i) => i % 251);
      const record = JSON.stringify({
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 0,
        state: "sealed",
        bytes: video.byteLength,
        durationSec: 2,
        sha256: "a".repeat(64),
      });
      for (const [name, body] of [
        [names[0]!, video],
        [names[1]!, record],
      ] as const) {
        const handle = await dir.getFileHandle(name, { create: true });
        const stream = await handle.createWritable();
        await stream.write(body);
        await stream.close();
      }
    }, piece);
    const stored = () =>
      page.evaluate(async ({ rootName, names }) => {
        let dir = await navigator.storage.getDirectory();
        for (const part of [rootName, "sess-rec-1", "0", "p_guest"]) {
          dir = await dir.getDirectoryHandle(part);
        }
        const files: number[][] = [];
        for (const name of names) {
          const file = await (await dir.getFileHandle(name)).getFile();
          files.push(Array.from(new Uint8Array(await file.arrayBuffer())));
        }
        return files;
      }, piece);
    const before = await stored();

    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", { level: 1, name: "Audio saved to project" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", {
        name: "Unsent video on this device (1 part)",
      }),
    ).toBeVisible();
    await expect(
      page
        .getByText("This page sends audio only. It doesn't send your video.", {
          exact: true,
        })
        .first(),
    ).toBeVisible();
    await expect(page.getByText(/You can close this tab/)).toHaveCount(0);
    await expectReadingSurfaceAxeClean(page);

    const download = page.waitForEvent("download");
    await page
      .getByRole("button", { name: "Save a copy of take 1, part 1" })
      .click();
    const saved = readFileSync(await (await download).path());
    expect(Array.from(saved)).toEqual(before[0]);
    await expect(
      page.getByRole("button", { name: "Save again: take 1, part 1" }),
    ).toBeVisible();
    await expectReadingSurfaceAxeClean(page);
    expect(await stored()).toEqual(before);
    expect(videoRequests).toEqual([]);
  });

  test("ended join link offers a copy of video when no audio is unsent", async ({
    page,
  }) => {
    const videoRequests: string[] = [];
    page.on("request", (request) => {
      if (new URL(request.url()).pathname.includes("/video/")) {
        videoRequests.push(request.url());
      }
    });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto("/");
    const path = [KEEPER_OPFS_ROOT, "sess-ended-1", "0", "p_guest"];
    await page.evaluate(async (parts) => {
      let dir = await navigator.storage.getDirectory();
      for (const part of parts) {
        dir = await dir.getDirectoryHandle(part, { create: true });
      }
      const handle = await dir.getFileHandle("video-0.mp4", { create: true });
      const stream = await handle.createWritable();
      await stream.write(new Uint8Array(4096).map((_, i) => i % 251));
      await stream.close();
    }, path);
    const stored = () =>
      page.evaluate(async (parts) => {
        let dir = await navigator.storage.getDirectory();
        for (const part of parts) {
          dir = await dir.getDirectoryHandle(part);
        }
        const files: [string, number[]][] = [];
        for await (const [name] of dir.entries()) {
          const file = await (await dir.getFileHandle(name)).getFile();
          files.push([
            name,
            Array.from(new Uint8Array(await file.arrayBuffer())),
          ]);
        }
        return files;
      }, path);
    const before = await stored();

    await page.goto("/rec/no-such-room-token");
    await expect(
      page.getByRole("heading", {
        level: 1,
        name: "This link doesn't open a room",
      }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Save your video here" }),
    ).toBeVisible();
    await expect(
      page.getByText(/A recovery link sends audio only/),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", {
        name: "Unsent video on this device (1 part)",
      }),
    ).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Save a local copy" }),
    ).toHaveCount(0);
    await expectReadingSurfaceAxeClean(page);

    const download = page.waitForEvent("download");
    await page
      .getByRole("button", { name: "Save a copy of take 1, part 1" })
      .click();
    const saved = readFileSync(await (await download).path());
    expect(Array.from(saved)).toEqual(before[0]?.[1]);
    await expect(
      page.getByRole("button", { name: "Save again: take 1, part 1" }),
    ).toBeVisible();
    expect(await stored()).toEqual(before);
    expect(videoRequests).toEqual([]);
  });

  test("offline relay identifies saved audio files and downloads only the selected file even with matching positions and sizes", async ({
    page,
  }) => {
    const token = "rec-local-copies";
    await page.route("**/api/relay/offline-record.js", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/javascript; charset=utf-8",
        body: readOfflineRelayScript(),
      }),
    );
    await page.route(`**/rec/${token}`, (route) =>
      route.fulfill({
        status: 503,
        contentType: "text/html; charset=utf-8",
        body: buildOfflineRelayHtml(),
      }),
    );
    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 503,
        contentType: "application/json",
        body: JSON.stringify({ detail: "host offline" }),
      }),
    );

    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto("/");
    const localFiles = [
      {
        sessionId: "sess-rec-1",
        take: 0,
        segment: 0,
        pcmBytes: 96_000,
        sampleMarker: 17,
        label: "Save file 1 · Take 1 segment 1 (0.1 MB)",
        filename: "file-1-full-quality-take-1-segment-1.wav",
      },
      {
        sessionId: "sess-rec-1",
        take: 0,
        segment: 1,
        pcmBytes: 192_000,
        sampleMarker: 17,
        label: "Save file 2 · Take 1 segment 2 (0.2 MB)",
        filename: "file-2-full-quality-take-1-segment-2.wav",
      },
      {
        sessionId: "sess-rec-1",
        take: 1,
        segment: 0,
        pcmBytes: 288_000,
        sampleMarker: 17,
        label: "Save file 3 · Take 2 segment 1 (0.3 MB)",
        filename: "file-3-full-quality-take-2-segment-1.wav",
      },
      {
        sessionId: "sess-rec-2",
        take: 0,
        segment: 0,
        pcmBytes: 96_000,
        sampleMarker: 71,
        label: "Save file 4 · Take 1 segment 1 (0.1 MB)",
        filename: "file-4-full-quality-take-1-segment-1.wav",
      },
    ];
    const seeds: Awaited<ReturnType<typeof seedOpfsKeeper>>[] = [];
    for (const {
      sessionId,
      take,
      segment,
      pcmBytes,
      sampleMarker,
    } of localFiles) {
      seeds.push(
        await seedOpfsKeeper(page, {
          sessionId,
          participantId: "p_guest",
          takeIndex: take,
          segmentIndex: segment,
          pcmBytes,
          sampleMarker,
        }),
      );
    }
    expect(seeds[0]!.byteLength).toBe(seeds[3]!.byteLength);
    expect(seeds[0]!.fileSha256).not.toBe(seeds[3]!.fileSha256);

    await page.goto(`/rec/${token}`);
    await expect(page.getByText(/4 full-quality audio files/)).toBeVisible();
    await expect(
      page.getByText(
        "While Studio is offline, this page can't tell which of these local recordings belongs to this link.",
        { exact: false },
      ),
    ).toBeVisible();
    await expect(
      page.getByText(
        "File modified times describe local files and may match.",
        {
          exact: false,
        },
      ),
    ).toBeVisible();
    await expect(
      page.getByText("File numbers also appear in download names.", {
        exact: false,
      }),
    ).toBeVisible();
    const actions = page.getByRole("button", { name: /^Save file / });
    const labels = localFiles.map(
      (entry, index) =>
        `${entry.label} · File modified ${seeds[index]!.modified}`,
    );
    await expect(actions).toHaveText(labels);
    await setRootFontSize(page, 32);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBe(await page.evaluate(() => document.documentElement.clientWidth));
    await expectReadingSurfaceAxeClean(page);
    const downloads: string[] = [];
    page.on("download", (download) =>
      downloads.push(download.suggestedFilename()),
    );
    const expectedDownloads: string[] = [];
    for (const index of [3, 1, 0, 2]) {
      const entry = localFiles[index]!;
      const seed = seeds[index]!;
      const downloadPromise = page.waitForEvent("download");
      await page
        .getByRole("button", { name: labels[index], exact: true })
        .click();
      const download = await downloadPromise;
      expect(download.suggestedFilename()).toBe(entry.filename);
      const downloadedPath = await download.path();
      expect(downloadedPath).toBeTruthy();
      const bytes = readFileSync(downloadedPath!);
      expect(bytes.byteLength).toBe(seed.byteLength);
      expect(createHash("sha256").update(bytes).digest("hex")).toBe(
        seed.fileSha256,
      );
      expectedDownloads.push(entry.filename);
      expect(downloads).toEqual(expectedDownloads);
    }
    await expect(actions).toHaveCount(4);
  });

  for (const storage of ["empty", "unreadable"]) {
    test(`offline relay cannot verify a recording with ${storage} browser storage`, async ({
      page,
    }) => {
      const token = "rec-offline-unverified";
      await routeOfflineRelay(page, token);
      const opened: string[] = [];
      page.on("websocket", (socket) => opened.push(socket.url()));
      page.on("request", (request) => {
        const path = new URL(request.url()).pathname;
        if (
          path.startsWith("/api/") &&
          path !== "/api/relay/offline-record.js" &&
          !(
            path === `/api/rec/${token}/bootstrap` && request.method() === "GET"
          )
        )
          opened.push(path);
      });
      await page.addInitScript((unreadable) => {
        if (unreadable)
          navigator.storage.getDirectory = () =>
            Promise.reject(new DOMException("refused", "SecurityError"));
        navigator.mediaDevices.getUserMedia = () => {
          document.documentElement.dataset.micRequested = "true";
          return Promise.reject(
            new DOMException("unexpected", "NotAllowedError"),
          );
        };
      }, storage === "unreadable");
      await page.clock.install();
      await page.goto(`/rec/${token}`);
      await expect(
        page.getByText(/couldn't verify a recording on this device/i),
      ).toBeVisible();
      await expect(page.getByText(/on the original device/i)).toBeVisible();
      await pollOnce(page);
      await expect(page.locator("#offline-recovery")).not.toContainText(
        /deleted|missing|recordings to send|audio is saved|no recording/i,
      );
      await expect(
        page.getByRole("button", { name: /save|download/i }),
      ).toHaveCount(0);
      await expect(page.locator("html")).not.toHaveAttribute(
        "data-mic-requested",
        "true",
      );
      expect(opened).toEqual([]);
    });
  }

  test("offline relay downloads only confirmed audio and keeps pending audio across reopen", async ({
    page,
    context,
  }) => {
    const token = "rec-offline-pending";
    const link = `/rec/${token}`;
    await routeOfflineRelay(page, token);
    await page.goto(link);
    const seed = (segmentIndex: number) =>
      seedOpfsKeeper(page, {
        sessionId: "sess-local",
        takeIndex: 0,
        participantId: "p_guest",
        segmentIndex,
        pcmBytes: segmentIndex === 0 ? 2 * 1024 * 1024 : 2880,
        sampleMarker: 21 + segmentIndex,
        provisionalName: true,
      });
    const confirmed = await seed(0);
    for (let i = 1; i <= 9; i++) await seed(i);
    const change = (tab: Page, index: number, state: string) =>
      tab.evaluate(
        async ({ root, index, state }) => {
          let dir = await navigator.storage.getDirectory();
          for (const name of [root, "sess-local", "0", "p_guest"])
            dir = await dir.getDirectoryHandle(name);
          const name = `${index}.json`;
          if (state === "missing") return dir.removeEntry(name);
          if (state === "duplicate") {
            const other = await dir.getFileHandle(`${index}.wav`, {
              create: true,
            });
            const stream = await other.createWritable();
            await stream.write(new Uint8Array(2924));
            return stream.close();
          }
          const handle = await dir.getFileHandle(name);
          const meta = JSON.parse(await (await handle.getFile()).text());
          if (state === "no-hash") delete meta.fileSha256;
          else if (state === "no-size") delete meta.byteLength;
          else if (state === "wrong-hash") meta.fileSha256 = "a".repeat(64);
          else if (state === "wrong-size") meta.byteLength++;
          else if (state === "invalid") meta.clippingRegions = "broken";
          else {
            if (state !== "conflicting") delete meta.complete;
            if (state === "excluded")
              Object.assign(meta, {
                excluded: true,
                start_wall_ms: 10,
                end_wall_ms: 40,
              });
            else
              Object.assign(meta, {
                waiting: true,
                wallMs: 10,
                upperWall: null,
              });
          }
          const stream = await handle.createWritable();
          await stream.write(JSON.stringify(meta));
          await stream.close();
        },
        { root: KEEPER_OPFS_ROOT, index, state },
      );
    await change(page, 1, "waiting");
    await change(page, 2, "excluded");
    await change(page, 3, "missing");
    await change(page, 4, "conflicting");
    await change(page, 5, "wrong-size");
    await change(page, 6, "invalid");
    await change(page, 7, "duplicate");
    await change(page, 8, "no-hash");
    await change(page, 9, "no-size");
    const before = await opfsSnapshot(page);
    await page.close();
    const reopened = await context.newPage();
    await routeOfflineRelay(reopened, token);
    await reopened.goto(link);
    await expect(
      reopened.getByText(/waiting for room confirmation/i),
    ).toBeVisible();
    await expect(
      reopened.getByText(/missing or unreadable recording details/i),
    ).toBeVisible();
    await expect(reopened.getByRole("button")).toHaveCount(1);
    const available = reopened.getByRole("button", {
      name: "Download available audio",
    });
    const downloads: string[] = [];
    reopened.on("download", (d) => downloads.push(d.suggestedFilename()));
    // A confirmed file can remain under its provisional name on browsers
    // without atomic move. Integrity checks must fit small read budgets.
    await reopened.evaluate(() => {
      const read = Blob.prototype.arrayBuffer;
      Blob.prototype.arrayBuffer = async function () {
        if (this.size > 1024 * 1024) throw new RangeError("oversized read");
        return read.call(this);
      };
    });
    const next = reopened.waitForEvent("download");
    await available.click();
    const bytes = readFileSync((await (await next).path())!);
    expect(createHash("sha256").update(bytes).digest("hex")).toBe(
      confirmed.fileSha256,
    );
    await reopened.reload(); // restore unrestricted reads for the independent snapshot
    expect(await opfsSnapshot(reopened)).toEqual(before);

    // A well-formed digest for different PCM cannot authorize an export.
    await change(reopened, 0, "wrong-hash");
    const wrong = await opfsSnapshot(reopened);
    await reopened.reload();
    await available.click();
    await expect(
      reopened.getByText(/reopen this link to check/i),
    ).toBeVisible();
    expect(await opfsSnapshot(reopened)).toEqual(wrong);

    // An inventory change in another tab must invalidate the displayed offer.
    await seedOpfsKeeper(reopened, {
      sessionId: "sess-local",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      pcmBytes: 2880,
      sampleMarker: 21,
      provisionalName: true,
    });
    await reopened.reload();
    await expect(available).toBeVisible();
    await change(reopened, 0, "waiting");
    const pending = await opfsSnapshot(reopened);
    await available.click();
    await expect(
      reopened.getByText(/reopen this link to check/i),
    ).toBeVisible();
    await reopened.reload();
    await expect(
      reopened.getByText(/no audio is available to download yet/i),
    ).toBeVisible();
    await expect(reopened.getByRole("button")).toHaveCount(0);
    await expectReadingSurfaceAxeClean(reopened);
    expect(await opfsSnapshot(reopened)).toEqual(pending);

    // No room history can identify a file with a missing recording marker.
    await change(reopened, 0, "missing");
    await change(reopened, 1, "missing");
    await reopened.reload();
    await expect(
      reopened.getByText(/missing or unreadable recording details/i),
    ).toBeVisible();
    await expect(
      reopened.getByText(/waiting for room confirmation/i),
    ).toHaveCount(0);
    await expect(reopened.getByRole("button")).toHaveCount(0);
    expect(downloads).toEqual(["full-quality-take-1-segment-1.wav"]);
  });

  test("cold-start offline relay HTML reads OPFS, exports lossless WAV, and reloads when Studio returns 200", async ({
    page,
  }) => {
    const token = "rec-cold-offline";
    const offlineHtml = buildOfflineRelayHtml();
    const offlineJs = readOfflineRelayScript();
    let studioOnline = false;
    let reloadedToSpa = false;

    await page.route("**/api/relay/offline-record.js", (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/javascript; charset=utf-8",
        body: offlineJs,
      }),
    );

    await page.route(`**/rec/${token}`, (route) => {
      if (!studioOnline) {
        return route.fulfill({
          status: 503,
          contentType: "text/html; charset=utf-8",
          body: offlineHtml,
        });
      }
      reloadedToSpa = true;
      return route.fallback();
    });

    await page.route(`**/api/rec/${token}/bootstrap`, (route) => {
      if (!studioOnline) {
        return route.fulfill({
          status: 503,
          contentType: "application/json",
          body: JSON.stringify({ detail: "host offline" }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(
          recoveryBootstrapPayload(token, {
            uploads: {
              session_id: "sess-rec-1",
              segments: [
                {
                  take_index: 0,
                  segment_index: 0,
                  participant_id: "p_guest",
                  acked_parts: [0],
                  expected_parts: 1,
                  file_ack: true,
                  landed: true,
                  land_failed: false,
                },
              ],
            },
          }),
        ),
      });
    });

    await page.route(new RegExp(`/api/rec/${token}/upload`), (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          session_id: "sess-rec-1",
          segments: [
            {
              take_index: 0,
              segment_index: 0,
              participant_id: "p_guest",
              acked_parts: [0],
              expected_parts: 1,
              file_ack: true,
              landed: true,
              land_failed: false,
            },
          ],
        }),
      }),
    );

    await page.goto("/");
    // Seed BOTH a 44-byte header-only empty WAV (in another session, must be
    // ignored) and an unfinalized mid-take crash WAV (dataSize=0 + 48001 PCM bytes).
    await page.evaluate(
      async ({ rootName, zeroHeader }) => {
        const root = await navigator.storage.getDirectory();
        const opfsRoot = await root.getDirectoryHandle(rootName, {
          create: true,
        });

        let emptyDir = opfsRoot;
        for (const part of ["sess-empty-header", "0", "p_guest"]) {
          emptyDir = await emptyDir.getDirectoryHandle(part, { create: true });
        }
        const emptyHandle = await emptyDir.getFileHandle("0.wav", {
          create: true,
        });
        const emptyStream = await emptyHandle.createWritable();
        await emptyStream.write(new Uint8Array(zeroHeader));
        await emptyStream.close();

        let dir = opfsRoot;
        for (const part of ["sess-rec-1", "0", "p_guest"]) {
          dir = await dir.getDirectoryHandle(part, { create: true });
        }
        const crashWav = new Uint8Array(zeroHeader.length + 48_001);
        crashWav.set(zeroHeader, 0);
        crashWav[44] = 42;
        crashWav[45] = 7;
        const crashHandle = await dir.getFileHandle("0.wav", { create: true });
        const crashStream = await crashHandle.createWritable();
        await crashStream.write(crashWav);
        await crashStream.close();

        const pendingMeta = {
          sessionId: "sess-rec-1",
          takeIndex: 0,
          participantId: "p_guest",
          segmentIndex: 0,
          sampleRate: 48000,
          joinOffsetMs: 0,
          samplesWritten: 0,
          complete: false,
        };
        const metaHandle = await dir.getFileHandle("0.json", { create: true });
        const metaStream = await metaHandle.createWritable();
        await metaStream.write(JSON.stringify(pendingMeta, null, 2));
        await metaStream.close();
      },
      {
        rootName: KEEPER_OPFS_ROOT,
        zeroHeader: Array.from(
          pcmWavHeader(0, KEEPER_SAMPLE_RATE, KEEPER_CHANNELS),
        ),
      },
    );

    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", { name: "Studio not open yet" }),
    ).toBeVisible();
    await expect(
      page.getByRole("heading", { name: "Recordings to send" }),
    ).toBeVisible();
    await expect(
      page.getByText("Waiting for host to come online"),
    ).toBeVisible();
    // Only the real crash WAV is counted; the 44-byte header-only file is ignored.
    await expect(page.getByText(/1 full-quality audio file/)).toBeVisible();
    await expectReadingSurfaceAxeClean(page);

    const downloadPromise = page.waitForEvent("download");
    await page.getByRole("button", { name: "Save a local copy" }).click();
    const download = await downloadPromise;
    expect(download.suggestedFilename()).toMatch(
      /^full-quality-take-1-segment-1\.wav$/,
    );
    const downloadedPath = await download.path();
    expect(downloadedPath).toBeTruthy();
    const exportedBytes = readFileSync(downloadedPath!);
    expect(exportedBytes.byteLength).toBe(PCM_WAV_HEADER_BYTES + 48_000);
    const exportedView = new DataView(
      exportedBytes.buffer,
      exportedBytes.byteOffset,
      exportedBytes.byteLength,
    );
    expect(exportedView.getUint32(4, true)).toBe(36 + 48_000);
    expect(exportedView.getUint32(40, true)).toBe(48_000);

    // Confirm OPFS 0.wav was NOT mutated by the read-only offline export.
    const opfsDataSize = await page.evaluate(async (rootName) => {
      const root = await navigator.storage.getDirectory();
      let dir = await root.getDirectoryHandle(rootName);
      for (const part of ["sess-rec-1", "0", "p_guest"]) {
        dir = await dir.getDirectoryHandle(part);
      }
      const file = await (await dir.getFileHandle("0.wav")).getFile();
      const head = await file.slice(0, 44).arrayBuffer();
      return new DataView(head).getUint32(40, true);
    }, KEEPER_OPFS_ROOT);
    expect(opfsDataSize).toBe(0);

    // Bring Studio back online -> offline-record.js polls bootstrap (200) and reloads into SPA.
    studioOnline = true;
    await expect.poll(() => reloadedToSpa, { timeout: 15_000 }).toBe(true);
    await expect(
      page.getByRole("heading", { level: 1, name: "Saved to project" }),
    ).toBeVisible({ timeout: 15_000 });
  });

  test("presign -> direct PUT -> commit uploads part bytes with credentials omitted and falls back per-part to relay on PUT failure", async ({
    page,
  }) => {
    const token = "rec-direct-put-e2e";
    const storageOrigin = "http://localhost:45999";
    await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
      route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify(recoveryBootstrapPayload(token)),
      }),
    );

    const events: string[] = [];
    const ackedParts = new Set<number>();
    let fileAck = false;
    let seeded = { byteLength: 0, fileSha256: "" };
    const storedObjects = new Map<string, Buffer>();

    await page.route(`${storageOrigin}/**`, async (route) => {
      const req = route.request();
      const corsHeaders = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "PUT, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type",
      };
      if (req.method() === "OPTIONS") {
        await route.fulfill({ status: 204, headers: corsHeaders });
        return;
      }
      expect(req.method()).toBe("PUT");
      const hdrs = req.headers();
      expect(hdrs["content-type"]).toBe("application/octet-stream");
      expect(hdrs["x-record-participant"]).toBeUndefined();
      expect(hdrs["x-record-lease"]).toBeUndefined();
      expect(hdrs["x-podcast-token"]).toBeUndefined();
      const key = new URL(req.url()).pathname.slice(1);
      if (key.endsWith("-part0")) {
        events.push("put-0-abort");
        await route.abort("failed");
        return;
      }
      events.push("put-1-ok");
      storedObjects.set(key, req.postDataBuffer() ?? Buffer.alloc(0));
      await route.fulfill({ status: 200, headers: corsHeaders, body: "" });
    });

    await page.route(new RegExp(`/api/rec/${token}/upload`), async (route) => {
      const req = route.request();
      const url = new URL(req.url());
      if (req.method() === "GET") {
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            session_id: "sess-rec-1",
            segments: [
              {
                take_index: 0,
                segment_index: 0,
                participant_id: "p_guest",
                acked_parts: [...ackedParts].sort((a, b) => a - b),
                expected_parts: 2,
                file_ack: fileAck,
                landed: fileAck,
                land_failed: false,
                file_sha256: fileAck ? seeded.fileSha256 : null,
                byte_length: fileAck ? seeded.byteLength : null,
              },
            ],
          }),
        });
        return;
      }
      if (url.pathname.endsWith("/upload/presign")) {
        const body = req.postDataJSON() as {
          part_seq: number;
          byte_length: number;
          sha256: string;
        };
        events.push(`presign-${body.part_seq}`);
        const objectKey = `rec-uploads/sess-rec-1/keeper/p_guest/0/0/${body.part_seq}-part${body.part_seq}`;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            mode: "direct",
            url: `${storageOrigin}/${objectKey}`,
            headers: { "Content-Type": "application/octet-stream" },
            object_key: objectKey,
          }),
        });
        return;
      }
      if (url.pathname.endsWith("/upload/commit")) {
        const body = req.postDataJSON() as {
          object_key: string;
          part_seq: number;
          sha256: string;
          final: boolean;
          expected_parts?: number;
          file_sha256?: string;
        };
        events.push(`commit-${body.part_seq}`);
        const uploaded = storedObjects.get(body.object_key);
        expect(uploaded).toBeDefined();
        expect(uploaded?.byteLength).toBe(64_000);
        expect(createHash("sha256").update(uploaded!).digest("hex")).toBe(
          body.sha256,
        );
        expect(body.final).toBe(true);
        expect(body.expected_parts).toBe(2);
        expect(body.file_sha256).toBe(seeded.fileSha256);
        ackedParts.add(body.part_seq);
        fileAck = true;
        await route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify({
            acked: true,
            take_index: 0,
            participant_id: "p_guest",
            segment_index: 0,
            part_seq: body.part_seq,
            file_ack: true,
            landed: true,
            land_failed: false,
          }),
        });
        return;
      }

      const partSeq = Number(url.searchParams.get("part_seq"));
      events.push(`relay-${partSeq}`);
      const relayBytes = req.postDataBuffer() ?? Buffer.alloc(0);
      expect(relayBytes.byteLength).toBe(RECORD_UPLOAD_PART_PCM_BYTES);
      expect(createHash("sha256").update(relayBytes).digest("hex")).toBe(
        url.searchParams.get("sha256"),
      );
      ackedParts.add(partSeq);
      await route.fulfill({
        status: 200,
        contentType: "application/json",
        body: JSON.stringify({
          acked: true,
          take_index: 0,
          participant_id: "p_guest",
          segment_index: 0,
          part_seq: partSeq,
          file_ack: false,
          landed: false,
          land_failed: false,
        }),
      });
    });

    await page.goto("/");
    seeded = await seedOpfsKeeper(page, {
      sessionId: "sess-rec-1",
      takeIndex: 0,
      participantId: "p_guest",
      segmentIndex: 0,
      pcmBytes: RECORD_UPLOAD_PART_PCM_BYTES + 64_000,
    });

    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", { level: 1, name: "Saved to project" }),
    ).toBeVisible({ timeout: 15_000 });
    expect(events).toEqual([
      "presign-0",
      "put-0-abort",
      "relay-0",
      "presign-1",
      "put-1-ok",
      "commit-1",
    ]);
  });
});

type SeededPiece = {
  sessionId: string;
  participantId: string;
  take: number;
  segment: number;
  state: "open" | "sealed" | "sent" | "stopped";
  code?: string;
  unplaced?: boolean;
  fileBytes: number;
  recordBytes?: number;
};

function pieceRecord(piece: SeededPiece): string {
  const identity = {
    v: 1,
    take: piece.take,
    segment: piece.segment,
    rung: "1080p30",
    startSec: 65,
    state: piece.state,
  };
  const text = JSON.stringify(
    piece.state === "open"
      ? identity
      : {
          ...identity,
          bytes: piece.recordBytes ?? piece.fileBytes,
          durationSec: 10,
          sha256: "a".repeat(64),
          ...(piece.state === "sent" ? { atMs: 1 } : {}),
          ...(piece.code ? { code: piece.code } : {}),
          ...(piece.unplaced ? { unplaced: true } : {}),
        },
  );
  expect(parseVideoSegmentRecord(text, piece.segment)?.state).toBe(piece.state);
  return text;
}

async function seedVideoPiece(page: Page, piece: SeededPiece): Promise<void> {
  await page.evaluate(
    async ({ parts, fileName, recordName, record, fileBytes }) => {
      let dir = await navigator.storage.getDirectory();
      for (const part of parts) {
        dir = await dir.getDirectoryHandle(part, { create: true });
      }
      for (const [name, data] of [
        [fileName, new Uint8Array(fileBytes).map((_, i) => i % 251)],
        [recordName, record],
      ] as const) {
        const handle = await dir.getFileHandle(name, { create: true });
        const stream = await handle.createWritable();
        await stream.write(data);
        await stream.close();
      }
    },
    {
      parts: [
        KEEPER_OPFS_ROOT,
        piece.sessionId,
        String(piece.take),
        piece.participantId,
      ],
      fileName: videoSegmentFileName(piece.segment),
      recordName: videoSegmentRecordName(piece.segment),
      record: pieceRecord(piece),
      fileBytes: piece.fileBytes,
    },
  );
}

async function opfsSnapshot(page: Page): Promise<string[]> {
  return page.evaluate(async () => {
    const found: string[] = [];
    const walk = async (dir: FileSystemDirectoryHandle, path: string) => {
      for await (const [name, handle] of dir.entries()) {
        const at = `${path}/${name}`;
        if (handle.kind === "directory") {
          await walk(handle as FileSystemDirectoryHandle, at);
          continue;
        }
        const file = await (handle as FileSystemFileHandle).getFile();
        const digest = await crypto.subtle.digest(
          "SHA-256",
          await file.arrayBuffer(),
        );
        found.push(
          `${at} ${String(file.size)} ${String(file.lastModified)} ${new Uint8Array(digest).join(".")}`,
        );
      }
    };
    await walk(await navigator.storage.getDirectory(), "");
    return found.sort();
  });
}

async function routeOfflineRelay(page: Page, token: string) {
  const relay = { online: false, loads: 0 };
  await page.route("**/api/relay/offline-record.js", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/javascript; charset=utf-8",
      body: readOfflineRelayScript(),
    }),
  );
  await page.route(`**/rec/${token}`, (route) => {
    relay.loads += 1;
    return route.fulfill({
      status: 503,
      contentType: "text/html; charset=utf-8",
      body: buildOfflineRelayHtml(),
    });
  });
  await page.route(`**/api/rec/${token}/bootstrap`, (route) =>
    route.fulfill({
      status: relay.online ? 200 : 503,
      contentType: "application/json",
      body: "{}",
    }),
  );
  return relay;
}

const PIECE = {
  sessionId: "sess-video",
  participantId: "p_guest",
  take: 0,
  fileBytes: 4096,
} as const;
const CANNOT_SEND =
  "This page can't send video. Save a copy of each part below and send the files to the host.";
const UNREAD = "We couldn't read all the video on this device.";
const HELD_NOTE =
  "The host is online. This page will reload by itself shortly.";

async function pollOnce(page: Page): Promise<void> {
  const polled = page.waitForResponse("**/bootstrap");
  await page.clock.runFor(4_000);
  await polled;
}

test.describe("unsent video on the relay's offline page", () => {
  test("a video-only guest saves copies, read only, and the page does not reload over them", async ({
    page,
    context,
  }) => {
    const token = "rec-video-only";
    const relay = await routeOfflineRelay(page, token);
    await page.goto("/api/health");
    await seedVideoPiece(page, {
      ...PIECE,
      segment: 0,
      state: "sealed",
      recordBytes: 3000,
    });
    await seedVideoPiece(page, { ...PIECE, segment: 1, state: "sent" });
    await seedVideoPiece(page, {
      ...PIECE,
      segment: 2,
      state: "stopped",
      code: "take_discarded",
    });
    await seedVideoPiece(page, {
      ...PIECE,
      segment: 3,
      state: "stopped",
      code: "too_large",
    });
    await seedVideoPiece(page, { ...PIECE, segment: 4, state: "open" });
    await seedVideoPiece(page, { ...PIECE, segment: 5, state: "open" });
    const writer = await context.newPage();
    await writer.goto("/api/health");
    await writer.evaluate(
      (name) =>
        new Promise<void>((held) => {
          void navigator.locks.request(name, () => {
            held();
            return new Promise<void>(() => undefined);
          });
        }),
      videoSegmentLockName(PIECE.sessionId, 0, PIECE.participantId, 5),
    );
    const before = await opfsSnapshot(writer);

    await page.setViewportSize({ width: 320, height: 568 });
    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", {
        name: "Unsent video on this device (4 parts)",
      }),
    ).toBeVisible();
    await expect(page.getByText(CANNOT_SEND)).toBeVisible();
    await expect(page.getByText(/send automatically/i)).toHaveCount(0);
    await expect(page.getByText("Recordings to send")).toHaveCount(0);
    await expect(
      page.getByText("Finishing this part…").filter({ visible: true }),
    ).toHaveCount(1);
    await expect(
      page.getByRole("button", { name: /^Save a copy of / }),
    ).toHaveCount(3);
    await expect(
      page.getByText("Take 1, part 5 · 4 KiB · may end early"),
    ).toBeVisible();
    await expectReadingSurfaceAxeClean(page);

    const saving = page.waitForEvent("download");
    await page
      .getByRole("button", { name: "Save a copy of take 1, part 1" })
      .click();
    const download = await saving;
    expect(download.suggestedFilename()).toBe(
      "video-take-1-part-1-from-01m05s.mp4",
    );
    expect(readFileSync((await download.path())!)).toEqual(
      Buffer.from(new Uint8Array(3000).map((_, i) => i % 251)),
    );
    await expect(
      page.getByRole("button", { name: "Save again: take 1, part 1" }),
    ).toBeVisible();

    relay.online = true;
    await expect(page.getByText(HELD_NOTE)).toBeVisible({ timeout: 15_000 });
    expect(relay.loads).toBe(1);
    expect(await opfsSnapshot(writer)).toEqual(before);

    await writer.close();
    await expect(
      page.getByRole("button", { name: "Save a copy of take 1, part 6" }),
    ).toBeVisible({ timeout: 15_000 });
    await page.getByRole("button", { name: "Reload page" }).click();
    await expect.poll(() => relay.loads).toBe(2);
  });

  test("a sent piece the host could not add is offered until it is in the project", async ({
    page,
  }) => {
    const token = "rec-video-unplaced";
    await routeOfflineRelay(page, token);
    await page.goto("/api/health");
    const unplaced = {
      ...PIECE,
      segment: 0,
      state: "sent",
      unplaced: true,
    } as const;
    await seedVideoPiece(page, unplaced);
    await seedVideoPiece(page, { ...PIECE, segment: 1, state: "sent" });
    const before = await opfsSnapshot(page);
    await page.goto(`/rec/${token}`);
    await expect(
      page.getByRole("heading", {
        name: "Video to save from this device (1 part)",
      }),
    ).toBeVisible();
    await expect(
      page.getByText(
        "Take 1, part 1 · 1:05 to 1:15 · 4 KiB · sent, not in the project yet",
      ),
    ).toBeVisible();
    await expect(page.getByRole("listitem")).toHaveCount(1);

    const saving = page.waitForEvent("download");
    await page
      .getByRole("button", { name: "Save a copy of take 1, part 1" })
      .click();
    await saving;
    expect(await opfsSnapshot(page)).toEqual(before);

    await seedVideoPiece(page, { ...unplaced, unplaced: false });
    await page
      .getByRole("button", { name: "Save again: take 1, part 1" })
      .click();
    await expect(
      page.getByRole("listitem").getByText("This part has been sent."),
    ).toBeVisible();
  });

  test("audio and video are both listed, and several recordings are numbered", async ({
    page,
  }) => {
    const token = "rec-audio-video";
    const relay = await routeOfflineRelay(page, token);
    await page.goto("/api/health");
    await seedOpfsKeeper(page, {
      sessionId: "sess-video",
      participantId: "p_guest",
      takeIndex: 0,
      segmentIndex: 0,
      pcmBytes: 96_000,
    });
    for (const sessionId of ["sess-video", "sess-zed"]) {
      await seedVideoPiece(page, {
        ...PIECE,
        sessionId,
        segment: 0,
        state: "sealed",
      });
    }
    await page.goto(`/rec/${token}`);
    await expect(
      page.getByText(
        /Keep this tab open: if this link still works, sending starts when the host is online\./,
      ),
    ).toBeVisible();
    await expect(page.getByText(CANNOT_SEND)).toBeVisible();
    await expect(
      page.getByRole("button", {
        name: "Save a copy of recording 2, take 1, part 1",
      }),
    ).toBeVisible();

    await seedVideoPiece(page, {
      ...PIECE,
      sessionId: "sess-zed",
      segment: 0,
      state: "sent",
    });
    await page
      .getByRole("button", {
        name: "Save a copy of recording 2, take 1, part 1",
      })
      .click();
    await expect(
      page.getByRole("listitem").getByText("This part has been sent."),
    ).toBeVisible();

    relay.online = true;
    await expect.poll(() => relay.loads, { timeout: 15_000 }).toBe(2);
  });

  for (const withAudio of [true, false]) {
    test(`a saved copy holds the reload for a minute, then the page reloads by itself (${withAudio ? "audio and video" : "video only"})`, async ({
      page,
    }) => {
      const token = `rec-held-${withAudio ? "av" : "v"}`;
      const relay = await routeOfflineRelay(page, token);
      await page.clock.install();
      await page.goto("/api/health");
      if (withAudio) {
        await seedOpfsKeeper(page, {
          sessionId: "sess-video",
          participantId: "p_guest",
          takeIndex: 0,
          segmentIndex: 0,
          pcmBytes: 96_000,
        });
      }
      await seedVideoPiece(page, { ...PIECE, segment: 0, state: "sealed" });
      await page.goto(`/rec/${token}`);

      const save = async (name: string) => {
        const saving = page.waitForEvent("download");
        await page.getByRole("button", { name }).click();
        await saving;
      };
      await save("Save a copy of take 1, part 1");

      const waiting = page.getByText("Waiting for host to come online");
      const note = page.getByText(HELD_NOTE);
      const reload = page.getByRole("button", { name: "Reload page" });
      relay.online = true;
      await pollOnce(page);
      await expect(note).toBeVisible();
      await expect(reload).toBeVisible();
      await expect(waiting).toBeHidden();

      relay.online = false;
      await pollOnce(page);
      await expect(note).toBeHidden();
      await expect(reload).toBeHidden();
      await expect(waiting).toBeVisible();

      relay.online = true;
      await page.clock.fastForward(30_000);
      await save("Save again: take 1, part 1");
      await page.clock.fastForward(45_000);
      await pollOnce(page);
      await pollOnce(page);
      await expect(note).toBeVisible();
      expect(relay.loads).toBe(1);

      await page.clock.fastForward(20_000);
      await expect.poll(() => relay.loads).toBe(2);
      relay.online = false;

      await expect(
        page.getByRole("heading", {
          name: "Unsent video on this device (1 part)",
        }),
      ).toBeVisible();
      await expect(page.getByText(CANNOT_SEND)).toBeVisible();
      await expect(
        page.getByRole("button", { name: "Save a copy of take 1, part 1" }),
      ).toBeVisible();
      await expect(waiting).toBeVisible();
      await expect(note).toBeHidden();
    });
  }

  test("storage it cannot read is said, never read as no video", async ({
    page,
  }) => {
    const token = "rec-video-unread";
    await routeOfflineRelay(page, token);
    await page.goto("/api/health");
    await seedVideoPiece(page, { ...PIECE, segment: 0, state: "sealed" });
    await seedVideoPiece(page, { ...PIECE, segment: 1, state: "sealed" });
    await page.addInitScript((name) => {
      const read = FileSystemDirectoryHandle.prototype.getFileHandle;
      const refusal = window as unknown as { allowVideo?: boolean };
      FileSystemDirectoryHandle.prototype.getFileHandle = function (
        file,
        options,
      ) {
        return file === name && !refusal.allowVideo
          ? Promise.reject(new DOMException("refused", "SecurityError"))
          : read.call(this, file, options);
      };
    }, videoSegmentRecordName(1));
    await page.goto(`/rec/${token}`);
    await expect(page.getByText(UNREAD)).toBeVisible();
    await expect(
      page.getByRole("button", { name: "Save a copy of take 1, part 1" }),
    ).toBeVisible();
    await page.evaluate(() => {
      (window as unknown as { allowVideo: boolean }).allowVideo = true;
    });
    await page.getByRole("button", { name: "Check again" }).click();
    await expect(
      page.getByRole("button", { name: "Save a copy of take 1, part 2" }),
    ).toBeVisible();
    await expect(page.getByText(UNREAD)).toBeHidden();

    await page.addInitScript(() => {
      navigator.storage.getDirectory = () =>
        Promise.reject(new DOMException("refused", "SecurityError"));
    });
    await page.reload();
    await expect(page.getByText(UNREAD)).toBeVisible();
    await expect(
      page.getByText(/Browser storage couldn't be read/),
    ).toBeVisible();
  });
});

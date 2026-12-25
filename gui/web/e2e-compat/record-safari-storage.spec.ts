import { type BrowserContext, expect, type Page, test } from "@playwright/test";
import { keeperContextSource, RECORDER_CONTEXT } from "../e2e/keeperContexts";
import {
  keeperWavBytes,
  ONE_SECOND_KEEPER_PCM_BYTES,
  ONE_SECOND_KEEPER_WAV_BYTES,
  recordingWavs,
} from "../e2e/keeperOpfs";
import {
  clickHostTransport,
  createRecordRoom,
  expectHostSeesJoined,
  expectRoomAlert,
  fillDisplayNameField,
  HOST_PARTICIPANT_ID,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  openRecordLink,
  recordParticipantId,
  roomPill,
  roomTile,
  stopHostTake,
  waitForSegmentsAcked,
  waitForTakeLanded,
} from "../e2e/recordRoom";
import { withShareableProject } from "../e2e/shareableProject";
import { withBrowserPages } from "../e2e/twoBrowserPages";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";

const OPFS_UNAVAILABLE_TEXT =
  "Update it (on an iPhone or iPad, update iOS), or open this page in a current Chrome, Edge, Firefox or Safari.";
const CANT_RECORD_REGION = "Can't record on this device";
const CANT_RECORD_ALERT =
  "Ava can't record on this device, so they can't join the take and you won't hear them.";
const STORAGE_FAILED_TEXT =
  "This device can't store your full-quality recording.";

async function withoutCreateWritable(context: BrowserContext): Promise<void> {
  await context.addInitScript(() => {
    Reflect.deleteProperty(FileSystemFileHandle.prototype, "createWritable");
    Reflect.deleteProperty(globalThis, "FileSystemWritableFileStream");
  });
}

async function withUnsupportedSyncWriter(context: BrowserContext) {
  await context.addInitScript(() => {
    class UnsupportedWriter extends EventTarget {
      onmessage: ((ev: { data: unknown }) => void) | null = null;
      onerror: (() => void) | null = null;
      onmessageerror: (() => void) | null = null;
      constructor() {
        super();
        queueMicrotask(() =>
          this.onmessage?.({ data: { type: "ready", supported: false } }),
        );
      }
      postMessage() {}
      terminate() {}
    }
    const RealWorker = window.Worker;
    Object.defineProperty(window, "Worker", {
      value: new Proxy(RealWorker, {
        construct(target, args: ConstructorParameters<typeof Worker>) {
          return args[1]?.name === "sharecut-keeper-writer"
            ? new UnsupportedWriter()
            : Reflect.construct(target, args);
        },
      }),
      configurable: true,
    });
  });
}

async function createWritableIsGone(page: Page): Promise<boolean> {
  return page.evaluate(
    () =>
      typeof FileSystemFileHandle.prototype.createWritable === "undefined" &&
      typeof (globalThis as Record<string, unknown>)
        .FileSystemWritableFileStream === "undefined",
  );
}

async function workerHasOpfsSyncAccess(page: Page): Promise<boolean> {
  return page.evaluate(
    () =>
      new Promise<boolean>((resolve) => {
        const source = `postMessage(typeof navigator.storage?.getDirectory === "function" && typeof FileSystemFileHandle?.prototype?.createSyncAccessHandle === "function")`;
        const url = URL.createObjectURL(
          new Blob([source], { type: "text/javascript" }),
        );
        const worker = new Worker(url);
        worker.onmessage = (ev) => {
          worker.terminate();
          URL.revokeObjectURL(url);
          resolve(ev.data === true);
        };
        worker.onerror = () => {
          worker.terminate();
          URL.revokeObjectURL(url);
          resolve(false);
        };
      }),
  );
}

type TreeFile = { path: string; size: number; text: string | null };

async function keeperTree(page: Page): Promise<TreeFile[]> {
  return page.evaluate(async (rootName) => {
    const root = await navigator.storage.getDirectory();
    let recordings: FileSystemDirectoryHandle;
    try {
      recordings = await root.getDirectoryHandle(rootName);
    } catch {
      return [];
    }
    const out: Array<{ path: string; size: number; text: string | null }> = [];
    const walk = async (dir: FileSystemDirectoryHandle, prefix: string) => {
      for await (const [name, handle] of dir.entries()) {
        const childPath = `${prefix}/${name}`;
        if (handle.kind === "directory") {
          await walk(handle as FileSystemDirectoryHandle, childPath);
          continue;
        }
        try {
          const file = await (handle as FileSystemFileHandle).getFile();
          out.push({
            path: childPath,
            size: file.size,
            text: name.endsWith(".json") ? await file.text() : null,
          });
        } catch {
          out.push({ path: childPath, size: -1, text: null });
        }
      }
    };
    await walk(recordings, "");
    return out;
  }, KEEPER_OPFS_ROOT);
}

async function totalWavBytes(page: Page): Promise<number> {
  return ((await recordingWavs(page)) ?? []).reduce(
    (sum, wav) => sum + wav.size,
    0,
  );
}

async function expectPlayableKeepers(page: Page): Promise<void> {
  await expect
    .poll(
      async () => {
        const tree = await keeperTree(page);
        const wavs = tree.filter((file) => file.path.endsWith(".wav"));
        const metas = tree.filter((file) => file.path.endsWith(".json"));
        if (wavs.length === 0 || wavs.some((wav) => wav.size < 44)) {
          return "no readable wav";
        }
        const complete = wavs.every((wav) => {
          const meta = metas.find(
            (m) => m.path === wav.path.replace(/\.wav$/, ".json"),
          );
          if (!meta?.text) return false;
          const parsed = JSON.parse(meta.text) as {
            complete?: boolean;
            fileSha256?: string;
            byteLength?: number;
          };
          return (
            parsed.complete === true &&
            typeof parsed.fileSha256 === "string" &&
            parsed.byteLength === wav.size
          );
        });
        return complete ? "complete" : "pending";
      },
      { timeout: 30_000 },
    )
    .toBe("complete");
  const headers = (await recordingWavs(page)) ?? [];
  for (const wav of headers) {
    expect(wav.header.slice(0, 4)).toEqual([0x52, 0x49, 0x46, 0x46]);
    expect(wav.header.slice(8, 12)).toEqual([0x57, 0x41, 0x56, 0x45]);
  }
}

async function expectNoJournals(page: Page): Promise<void> {
  const tree = await keeperTree(page);
  expect(tree.filter((file) => file.path.endsWith(".sharecut-next"))).toEqual(
    [],
  );
}

test.describe("recording without createWritable", () => {
  test("records, pauses, resumes and stops through the sync writer", async ({
    browser,
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [RECORDER_CONTEXT, RECORDER_CONTEXT],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          await withoutCreateWritable(guest.context());
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);

          await markSharecutE2e(guest);
          await openRecordLink(guest, room.guest.token);
          expect(
            await workerHasOpfsSyncAccess(guest),
            "this engine must offer OPFS sync access handles in workers",
          ).toBe(true);
          expect(await createWritableIsGone(guest)).toBe(true);
          await fillDisplayNameField(guest, "Ava");
          await guest.getByRole("button", { name: "Allow microphone" }).click();
          await guest
            .getByRole("button", { name: "I'm wearing headphones" })
            .click();
          await expect(guest.getByText(STORAGE_FAILED_TEXT)).toHaveCount(0);
          await expect(
            guest.getByRole("button", { name: "Retry storage check" }),
          ).toHaveCount(0);
          await expect(
            guest.getByRole("button", { name: "Join and record" }),
          ).toBeEnabled();
          await guest.getByRole("button", { name: "Join and record" }).click();
          await expect(roomPill(guest)).toHaveText(/^Waiting for .+ to start$/);

          await expectHostSeesJoined(host, roomDlg, "Ava");
          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Record", exact: true }),
            projectPath,
            "Start",
            "recording",
          );
          await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
          await expect
            .poll(() => keeperWavBytes(guest), { timeout: 30_000 })
            .toBeGreaterThan(
              ONE_SECOND_KEEPER_WAV_BYTES + ONE_SECOND_KEEPER_PCM_BYTES,
            );

          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Pause take", exact: true }),
            projectPath,
            "Pause",
            "paused",
          );
          await expect(roomPill(guest)).toHaveText(/^Paused · \d+:\d{2}$/);
          await expectPlayableKeepers(guest);
          await expectNoJournals(guest);
          const pausedBytes = await totalWavBytes(guest);

          await clickHostTransport(
            host,
            roomDlg.getByRole("button", {
              name: "Resume recording",
              exact: true,
            }),
            projectPath,
            "Resume",
            "recording",
          );
          await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
          await expect
            .poll(() => totalWavBytes(guest), { timeout: 30_000 })
            .toBeGreaterThan(pausedBytes + 2 * ONE_SECOND_KEEPER_PCM_BYTES);

          await stopHostTake(host, roomDlg, projectPath);
          await expect(roomPill(guest)).toHaveText(/^(Saving · |Saved$)/);
          const guestId = await recordParticipantId(host, projectPath, "Ava");
          await waitForSegmentsAcked(host, projectPath, [
            guestId,
            HOST_PARTICIPANT_ID,
          ]);
          await waitForTakeLanded(host, projectPath);
          await expect(roomPill(guest)).toHaveText("Saved", {
            timeout: 30_000,
          });
          await expectNoJournals(guest);
          expect(await createWritableIsGone(guest)).toBe(true);
        },
      );
    });
  });

  test("a tab killed mid-take recovers through Finish saving", async ({
    browser,
  }) => {
    test.slow();
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [RECORDER_CONTEXT, RECORDER_CONTEXT],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          const context = guest.context();
          await withoutCreateWritable(context);
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);

          await markSharecutE2e(guest);
          await openRecordLink(guest, room.guest.token);
          expect(
            await workerHasOpfsSyncAccess(guest),
            "this engine must offer OPFS sync access handles in workers",
          ).toBe(true);
          await joinAsGuest(guest, room.guest.token, "Ava");
          await expectHostSeesJoined(host, roomDlg, "Ava");
          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Record", exact: true }),
            projectPath,
            "Start",
            "recording",
          );
          await expect(roomPill(guest)).toHaveText(/^\d+:\d{2} · Take \d+$/);
          await expect
            .poll(() => keeperWavBytes(guest), { timeout: 30_000 })
            .toBeGreaterThan(
              ONE_SECOND_KEEPER_WAV_BYTES + ONE_SECOND_KEEPER_PCM_BYTES / 2,
            );

          await guest.close({ runBeforeUnload: false });
          await stopHostTake(host, roomDlg, projectPath);

          const reopened = await context.newPage();
          await markSharecutE2e(reopened);
          await openRecordLink(reopened, room.guest.token);
          expect(await createWritableIsGone(reopened)).toBe(true);
          await expect
            .poll(() => keeperWavBytes(reopened), { timeout: 30_000 })
            .toBeGreaterThan(ONE_SECOND_KEEPER_WAV_BYTES);
          const recover = reopened.getByRole("button", {
            name: "Finish saving",
          });
          await expect(recover).toBeVisible({ timeout: 30_000 });
          await recover.click();
          await expect(recover).toBeHidden({ timeout: 30_000 });
          await expect(roomPill(reopened)).toHaveText("Saved", {
            timeout: 30_000,
          });
          await expectNoJournals(reopened);
        },
      );
    });
  });

  test("a browser with neither writer API shows the unsupported-storage copy, blocks Join, and stays calm after Not now", async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [RECORDER_CONTEXT, RECORDER_CONTEXT],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          await withoutCreateWritable(guest.context());
          await withUnsupportedSyncWriter(guest.context());
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          const roomDlg = await openHostRecordRoom(host);

          await markSharecutE2e(guest);
          await openRecordLink(guest, room.guest.token);
          await fillDisplayNameField(guest, "Ava");
          await guest.getByRole("button", { name: "Allow microphone" }).click();
          await guest
            .getByRole("button", { name: "I'm wearing headphones" })
            .click();
          await expect(guest.getByText(OPFS_UNAVAILABLE_TEXT)).toBeVisible();
          const join = guest.getByRole("button", { name: "Join and record" });
          await expect(join).toBeDisabled();
          await expect(
            guest.getByText("This browser can't record", { exact: true }),
          ).toBeVisible();
          await expect(
            guest.getByRole("button", { name: "Retry storage check" }),
          ).toHaveCount(0);
          await expect(guest.getByText(/recorded in full quality/)).toHaveCount(
            0,
          );
          await expect(
            guest.getByText(/so you can't join from this browser/),
          ).toBeVisible();
          const detailFont = await guest
            .locator('[data-step="storage"] .sys-status-detail')
            .evaluate((node) => getComputedStyle(node).fontFamily);
          const titleFont = await guest
            .locator('[data-step="storage"] .sys-status-title')
            .evaluate((node) => getComputedStyle(node).fontFamily);
          expect(detailFont).toBe(titleFont);

          await expect(roomTile(host, "Ava")).toHaveAccessibleName(
            "Ava, Can't record on this device",
          );
          await expect(roomTile(host, "Ava")).toContainText(
            "Can't record on this device",
          );
          await expectRoomAlert(host, CANT_RECORD_ALERT);

          await guest.getByRole("button", { name: "Not now" }).click();
          const bar = guest.getByRole("region", { name: CANT_RECORD_REGION });
          await expect(bar).toContainText(
            "This browser can't record, so you can't join the take.",
          );
          await expect(bar.getByText(OPFS_UNAVAILABLE_TEXT)).toBeVisible();
          await expect(
            bar.getByText(/can see that this browser can't record\./),
          ).toBeVisible();
          await expect(bar.getByRole("button")).toHaveCount(0);
          await expect(
            guest.getByRole("button", { name: "Join recording" }),
          ).toHaveCount(0);
          await expect(guest.getByText(/couldn't save/)).toHaveCount(0);
          await expect(guest.locator('[data-state="failed"]')).toHaveCount(0);
          await expect(roomTile(host, "Ava")).toHaveAccessibleName(
            "Ava, Can't record on this device",
          );
          await expectRoomAlert(host, CANT_RECORD_ALERT);
          await clickHostTransport(
            host,
            roomDlg.getByRole("button", { name: "Record", exact: true }),
            projectPath,
            "Start",
            "recording",
          );
          await expectRoomAlert(host, CANT_RECORD_ALERT);
          await expect(roomTile(host, "Ava")).toHaveAccessibleName(
            "Ava, Can't record on this device",
          );
          await expect(bar).toContainText(
            "This take is running without you. This browser can't record.",
          );
          await expect(bar.getByRole("button")).toHaveCount(0);
          await expect(guest.getByText(/couldn't save/)).toHaveCount(0);
          await expect(guest.locator('[data-state="failed"]')).toHaveCount(0);
        },
      );
    });
  });

  test("control: an unmodified browser joins with no storage failure", async ({
    browser,
  }) => {
    await withShareableProject(async (projectPath) => {
      await withBrowserPages(
        keeperContextSource(browser),
        [{}, RECORDER_CONTEXT],
        async ([host, guest]) => {
          if (!host || !guest) throw new Error("pages missing");
          await markSharecutE2e(host);
          await host.goto(`/?project=${encodeURIComponent(projectPath)}&e2e=1`);
          await expect(host.getByRole("heading", { level: 1 })).toBeVisible();
          const room = await createRecordRoom(host, projectPath);
          await markSharecutE2e(guest);
          await joinAsGuest(guest, room.guest.token, "Ava");
          await expect(guest.getByText(STORAGE_FAILED_TEXT)).toHaveCount(0);
        },
      );
    });
  });
});

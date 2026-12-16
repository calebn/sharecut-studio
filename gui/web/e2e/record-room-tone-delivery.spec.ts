import { type Browser, expect, type Page, test } from "@playwright/test";
import { KEEPER_OPFS_ROOT } from "../src/record/keeper/opfsPath";
import { expectFeedback } from "./feedback";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "./launchOptions";
import {
  createRecordRoom,
  joinAsGuest,
  markSharecutE2e,
  openHostRecordRoom,
  recordParticipantId,
} from "./recordRoom";
import { withShareableProject } from "./shareableProject";
import { goToStage, openProject } from "./stageNav";
import { projectJson } from "./touchTimeline";
import { inspectTrack } from "./trackHeader";
import { withBrowserPages } from "./twoBrowserPages";

test.use({
  launchOptions: { args: [...CHROMIUM_FAKE_MEDIA_ARGS] },
});

const RECORD_TONE = "Record 1 minute of room tone";
const NOT_SENT =
  "Your room tone could not be sent. It is still saved on this device.";
const SAVED = "Room tone saved to the project";

async function enableRoomTonePcmHarness(page: Page): Promise<void> {
  await page.addInitScript(() => {
    (
      window as unknown as { __SHARECUT_E2E_ROOM_TONE_PCM?: boolean }
    ).__SHARECUT_E2E_ROOM_TONE_PCM = true;
  });
}

function isRoomToneWrite(url: string, method: string): boolean {
  const parsed = new URL(url);
  return (
    parsed.pathname.endsWith("/upload") &&
    parsed.searchParams.get("kind") === "room_tone" &&
    method !== "GET"
  );
}

async function opfsRoomToneSha(page: Page): Promise<string> {
  return page.evaluate(async (rootName) => {
    const root = await navigator.storage.getDirectory();
    const walk = async (
      dir: FileSystemDirectoryHandle,
    ): Promise<File | null> => {
      for await (const [name, handle] of dir.entries()) {
        if (handle.kind === "directory") {
          const found = await walk(handle as FileSystemDirectoryHandle);
          if (found) return found;
        } else if (name.endsWith(".wav") && name.startsWith("p_")) {
          const file = await (handle as FileSystemFileHandle).getFile();
          return file;
        }
      }
      return null;
    };
    const dir = await root.getDirectoryHandle(rootName);
    const file = await walk(dir);
    if (!file) throw new Error("room-tone WAV was not saved in OPFS");
    const digest = await crypto.subtle.digest(
      "SHA-256",
      await file.arrayBuffer(),
    );
    return Array.from(new Uint8Array(digest), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  }, KEEPER_OPFS_ROOT);
}

test("a room tone that could not be sent is sent again from the device and shows saved only once it lands", async ({
  browser,
}: {
  browser: Browser;
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
      await markSharecutE2e(host);
      await enableRoomTonePcmHarness(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      const room = await createRecordRoom(host, projectPath);
      await openHostRecordRoom(host);

      await markSharecutE2e(guest);
      await enableRoomTonePcmHarness(guest);
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");

      const toneWrites: string[] = [];
      guest.on("request", (request) => {
        if (isRoomToneWrite(request.url(), request.method())) {
          toneWrites.push(request.method());
        }
      });
      let refused = false;
      await guest.route(
        (url) => {
          return (
            url.pathname.endsWith("/upload") &&
            url.searchParams.get("kind") === "room_tone" &&
            url.searchParams.get("final") === "true"
          );
        },
        async (route) => {
          if (!refused && route.request().method() === "POST") {
            refused = true;
            await route.abort("failed");
            return;
          }
          await route.fallback();
        },
      );

      await guest.getByRole("button", { name: "Devices", exact: true }).click();
      const devices = guest.getByRole("dialog", { name: "Devices" });
      await devices.getByRole("button", { name: RECORD_TONE }).click();

      await expect(devices.getByText(NOT_SENT)).toBeVisible();
      const sendAgain = devices.getByRole("button", { name: "Send again" });
      await expect(sendAgain).toBeVisible();
      await expect(
        devices.getByRole("button", { name: "Record again" }),
      ).toBeVisible();
      expect(refused).toBe(true);

      await sendAgain.click();
      await expect(devices.getByText(SAVED)).toBeVisible();
      await expect(devices.getByText(/uploaded/i)).toHaveCount(0);

      const rows = await host.request.get("/api/record/upload", {
        params: { path: projectPath },
      });
      expect(rows.ok(), await rows.text()).toBeTruthy();
      const { room_tone_status: statuses } = (await rows.json()) as {
        room_tone_status: Array<{
          participant_id: string;
          file_ack: boolean;
          landed: boolean;
          file_sha256: string | null;
        }>;
      };
      const row = statuses.find((status) => status.participant_id === guestId);
      expect(row).toMatchObject({ file_ack: true, landed: true });
      expect(row?.file_sha256).toBe(await opfsRoomToneSha(guest));
      expect(toneWrites).not.toContain("DELETE");
    });
  });
});

test("the host gives a track the room tone a session kept from the picker, and Undo takes it back", async ({
  browser,
}: {
  browser: Browser;
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [{}, {}], async ([host, guest]) => {
      await markSharecutE2e(host);
      await enableRoomTonePcmHarness(host);
      await openProject(host, projectPath, { query: "&e2e=1" });
      const room = await createRecordRoom(host, projectPath);
      await openHostRecordRoom(host);

      await markSharecutE2e(guest);
      await enableRoomTonePcmHarness(guest);
      await joinAsGuest(guest, room.guest.token, "Ava");
      await guest.getByRole("button", { name: "Devices", exact: true }).click();
      const devices = guest.getByRole("dialog", { name: "Devices" });
      await devices.getByRole("button", { name: RECORD_TONE }).click();
      await expect(devices.getByText(SAVED)).toBeVisible();

      const bedKind = async () => {
        const project = (await projectJson(host, projectPath)) as unknown as {
          tracks: Array<{ id: string; room_tone_kind?: string }>;
        };
        return project.tracks.find((t) => t.id === "reference")?.room_tone_kind;
      };
      expect(await bedKind()).toBe("none");

      await goToStage(host, "edit");
      await inspectTrack(host, "reference");
      const picker = host.getByRole("combobox", {
        name: "Use room tone from…",
      });
      await picker.selectOption({ label: "Session 1: Ava" });
      await host.getByRole("button", { name: "Use this room tone" }).click();

      await expectFeedback(host, "reference now uses that session's room tone");
      await expect.poll(bedKind).toBe("recorded");

      await host
        .locator(".ui-toast-region--app")
        .getByRole("button", { name: "Undo" })
        .click();
      await expect.poll(bedKind).toBe("none");
    });
  });
});

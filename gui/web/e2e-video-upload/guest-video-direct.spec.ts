import path from "node:path";
import {
  expect,
  type Locator,
  type Page,
  type Request,
  test,
} from "@playwright/test";
import { CHROMIUM_FAKE_MEDIA_ARGS } from "../e2e/launchOptions";
import { LAPTOP } from "../e2e/recordLiveTake";
import {
  createRecordRoom,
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

// The bucket this suite runs beside is not offered to a page on this computer,
// so without the `X-ShareCut-Relayed` header the other specs add, a guest's
// video goes straight to the host's page (#6041).

const ROTATE_SEC = 6;
const PRESIGN = /\/api\/rec\/[^/]+\/video\/segments\/presign$/;

test.use({
  launchOptions: {
    args: [
      ...CHROMIUM_FAKE_MEDIA_ARGS,
      "--disable-features=WebRtcHideLocalIpsWithMdns",
    ],
  },
});

const pathOf = (request: Request) => new URL(request.url()).pathname;

function requestsOf(page: Page, wanted: (request: Request) => boolean) {
  const seen: Request[] = [];
  page.on("request", (request) => {
    if (wanted(request)) seen.push(request);
  });
  return seen;
}

test("guest video goes straight to the host's page and lands", async ({
  browser,
}) => {
  test.setTimeout(420_000);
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
      await guest.addInitScript((rotateSec) => {
        (
          window as unknown as { __SHARECUT_E2E_VIDEO_ROTATE_SEC?: number }
        ).__SHARECUT_E2E_VIDEO_ROTATE_SEC = rotateSec;
      }, ROTATE_SEC);
      const guestPuts = requestsOf(guest, (r) => r.method() === "PUT");
      const presigns = requestsOf(guest, (r) => PRESIGN.test(pathOf(r)));
      const hostPuts = requestsOf(
        host,
        (r) => r.method() === "PUT" && pathOf(r) === "/api/record/video/part",
      );
      const answered = guest.waitForResponse(
        (response) => PRESIGN.test(new URL(response.url()).pathname),
        { timeout: 90_000 },
      );
      await joinAsGuest(guest, room.guest.token, "Ava");
      const guestId = await recordParticipantId(host, projectPath, "Ava");

      await guest.getByRole("button", { name: "Enable camera" }).click();
      await startHostTake(host, roomDlg, projectPath);
      const answer = await answered;
      expect(await answer.json()).toMatchObject({
        mode: "peer",
        checksum: "sha256",
      });
      await expect(
        host.getByText(
          /^Ava's video is coming in, .+ so far\. Keep this page open\.$/,
        ),
      ).toBeVisible({ timeout: 60_000 });

      await stopHostTake(host, roomDlg, projectPath);
      await waitForSegmentsAcked(host, projectPath, [guestId], {
        timeout: 90_000,
      });
      const { "x-record-participant": participant, "x-record-lease": lease } =
        presigns[0]!.headers();
      const states = async () => {
        const res = await host.request.get(
          `/api/rec/${room.guest.token}/video/segments`,
          {
            headers: {
              "X-Record-Participant": participant!,
              "X-Record-Lease": lease!,
            },
          },
        );
        if (!res.ok()) return [`status ${String(res.status())}`];
        const { segments } = (await res.json()) as {
          segments: { state: string }[];
        };
        return [...new Set(segments.map((segment) => segment.state))];
      };
      await expect
        .poll(states, { timeout: 180_000, intervals: [2_000] })
        .toEqual(["landed"]);
      await expect(
        guest.getByText("Saved to project. You can close this page."),
      ).toBeVisible({ timeout: 90_000 });

      expect(hostPuts.length).toBeGreaterThan(0);
      for (const put of hostPuts) {
        expect(put.headers()["x-record-video-ticket"]).toBeTruthy();
      }
      expect(guestPuts).toEqual([]);
      await expect(host.getByText(/^Ava's video is coming in/)).toHaveCount(0, {
        timeout: 30_000,
      });
    });
  }, switchE2eProject);
});

const PRESIGN_ROUTE = "**/api/rec/*/video/segments/presign";
const PART_ROUTE = "**/api/record/video/part*";
const AWAY_LINE =
  "Some camera video hasn't arrived, because your page wasn't in the live room to take it.";
/** The host is not told of a refusal younger than this while the room is open. */
const BLIP_MS = 61_000;

const SHOT_SIZES = [
  ["phone", { width: 390, height: 844 }],
  ["tablet", { width: 820, height: 1180 }],
  ["desktop", { width: 1280, height: 800 }],
] as const;

async function shootHost(
  host: Page,
  name: string,
  target: () => Promise<Locator>,
) {
  const dir = process.env.E2E_SHOTS_DIR ?? test.info().outputDir;
  const before = host.viewportSize()!;
  for (const [size, viewport] of SHOT_SIZES) {
    await host.setViewportSize(viewport);
    for (const colorScheme of ["light", "dark"] as const) {
      await host.emulateMedia({ colorScheme });
      await (await target()).scrollIntoViewIfNeeded();
      await host.screenshot({
        path: path.join(dir, `${name}-${size}-${colorScheme}.png`),
        animations: "disabled",
      });
    }
  }
  await host.setViewportSize(before);
  await host.emulateMedia({ colorScheme: null });
}

const cameraToggle = (host: Page) =>
  host.getByRole("button", { name: /^Camera video/ });

async function cameraPanel(host: Page): Promise<Locator> {
  const toggle = cameraToggle(host);
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    // On a phone, the Comments sheet rests over the line between takes.
    const comments = host.getByRole("dialog", { name: "Comments and takes" });
    if (await comments.isVisible()) {
      await comments.getByRole("button", { name: "Close" }).click();
    }
    await toggle.click();
  }
  return host.locator(".stage-host-record-video");
}

async function joinWithCamera(guest: Page, token: string, name: string) {
  await markSharecutE2e(guest);
  await guest.addInitScript((rotateSec) => {
    (
      window as unknown as { __SHARECUT_E2E_VIDEO_ROTATE_SEC?: number }
    ).__SHARECUT_E2E_VIDEO_ROTATE_SEC = rotateSec;
  }, ROTATE_SEC);
  await joinAsGuest(guest, token, name);
}

type AwayRoom = {
  host: Page;
  guest: Page;
  second: Page;
  projectPath: string;
  token: string;
  /** From here on the first guest's page can't ask about its video again. */
  holdRetries: () => void;
  /** Opens the host's page again, on the Record room. */
  comeBack: () => Promise<Locator>;
};

/**
 * A host and a guest whose video waits until the host's page has gone: with no
 * bucket for a page on this computer, nothing can take it then.
 */
async function withHostAway(
  pages: Page[],
  projectPath: string,
  run: (room: AwayRoom) => Promise<void>,
) {
  const [host, guest, second] = pages as [Page, Page, Page];
  await markSharecutE2e(host);
  await openProject(host, projectPath, { query: "&e2e=1" });
  const room = await createRecordRoom(host, projectPath, undefined, {
    withVideo: true,
  });
  const roomDlg = await openHostRecordRoom(host);
  let release = () => {};
  const gone = new Promise<void>((resolve) => {
    release = resolve;
  });
  let held = false;
  await guest.route(PRESIGN_ROUTE, async (route) => {
    await gone;
    await (held ? route.abort() : route.continue()).catch(() => undefined);
  });
  await joinWithCamera(guest, room.guest.token, "Ava");
  const guestId = await recordParticipantId(host, projectPath, "Ava");
  await guest.getByRole("button", { name: "Enable camera" }).click();
  await startHostTake(host, roomDlg, projectPath);
  await host.waitForTimeout(ROTATE_SEC * 1000 + 2_000);
  await stopHostTake(host, roomDlg, projectPath);
  await waitForSegmentsAcked(host, projectPath, [guestId], {
    timeout: 90_000,
  });
  await host.goto("about:blank");
  // The server hears of the closed socket a moment later.
  await host.waitForTimeout(3_000);
  const refused = guest.waitForResponse(
    (response) => PRESIGN.test(new URL(response.url()).pathname),
    { timeout: 90_000 },
  );
  release();
  expect(await (await refused).json()).toEqual({ mode: "unavailable" });
  await run({
    host,
    guest,
    second,
    projectPath,
    token: room.guest.token,
    holdRetries: () => {
      held = true;
    },
    comeBack: async () => {
      await openProject(host, projectPath, { query: "&e2e=1" });
      return openHostRecordRoom(host);
    },
  });
}

test("video refused while the host's page was away goes once it is back", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP, LAPTOP], (pages) =>
      withHostAway(pages, projectPath, async ({ host, guest, comeBack }) => {
        await comeBack();
        await expect(
          guest.getByText("Saved to project. You can close this page."),
        ).toBeVisible({ timeout: 180_000 });
        await expect(cameraToggle(host)).toContainText("Some sent by Ava", {
          timeout: 60_000,
        });
        await expect(await cameraPanel(host)).not.toContainText(AWAY_LINE);
      }),
    );
  }, switchE2eProject);
});

test("the host is told what camera video is refused or waiting, and can dismiss it later", async ({
  browser,
}) => {
  test.setTimeout(420_000);
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [LAPTOP, LAPTOP, LAPTOP], (pages) =>
      withHostAway(pages, projectPath, async (away) => {
        const { host, second, token, holdRetries, comeBack } = away;
        holdRetries();
        await host.waitForTimeout(BLIP_MS);
        const roomDlg = await comeBack();
        await expect(cameraToggle(host)).toContainText("Check Ava's video", {
          timeout: 60_000,
        });
        await expect(await cameraPanel(host)).toContainText(AWAY_LINE);

        await host.route(PART_ROUTE, (route) => route.abort());
        await joinWithCamera(second, token, "Ben");
        await second.getByRole("button", { name: "Enable camera" }).click();
        await startHostTake(host, roomDlg, projectPath);
        await host.waitForTimeout(ROTATE_SEC * 1000 + 2_000);
        await stopHostTake(host, roomDlg, projectPath);
        const ben = (await cameraPanel(host))
          .getByRole("listitem")
          .filter({ hasText: "Ben" });
        await expect(ben).toContainText(/\d still to send/, {
          timeout: 90_000,
        });
        await shootHost(host, "room", () => cameraPanel(host));

        await host.unroute(PART_ROUTE);
        const retry = second.getByRole("button", { name: "Try again" });
        await expect
          .poll(
            async () => {
              if (await retry.isVisible()) await retry.click();
              return ben.textContent();
            },
            { timeout: 180_000, intervals: [2_000] },
          )
          .not.toMatch(/still to (send|arrive)/);

        await host
          .locator(".sys-room-view-header--embedded")
          .getByRole("button", { name: "End room", exact: true })
          .click();
        await host
          .getByRole("dialog")
          .getByRole("button", { name: "End room", exact: true })
          .click();
        await host
          .getByRole("button", { name: "End room without the rest" })
          .click({ timeout: 90_000 });
        const card = host.locator(".sys-group").filter({ hasText: "Ava" });
        await expect(card).toContainText(AWAY_LINE, { timeout: 60_000 });
        await shootHost(host, "ended", async () => card);
        await createRecordRoom(host, away.projectPath, undefined, {
          withVideo: true,
        });
        await host.reload();
        await openHostRecordRoom(host);
        const dismiss = host.getByRole("button", {
          name: /^Dismiss missing video from /,
        });
        await expect(dismiss).toBeVisible({ timeout: 60_000 });
        await shootHost(host, "kept", async () => dismiss);
        await dismiss.click();
        await expect(card).toHaveCount(0);
        await host.reload();
        await openHostRecordRoom(host);
        await expect(cameraToggle(host)).toContainText("No guest video yet", {
          timeout: 60_000,
        });
        await expect(card).toHaveCount(0);
      }),
    );
  }, switchE2eProject);
});

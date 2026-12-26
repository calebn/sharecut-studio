import { expect, type Page, type Request, test } from "@playwright/test";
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

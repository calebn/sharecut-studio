import { unlink } from "node:fs/promises";
import { dirname, join } from "node:path";
import {
  type BrowserContextOptions,
  expect,
  type Page,
  type Request,
  test,
} from "@playwright/test";
import { expectReadingSurfaceAxeClean } from "./axe";
import { postDocumentCommand, waiveRefineGate } from "./documentCommand";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
  type ReviewShareRole,
} from "./shareNavigation";
import { parseTimecodeSec } from "./timecode";
import { pressWordThatCannotSelect, selectWord } from "./transcriptEdit";
import { withBrowserPages } from "./twoBrowserPages";

/**
 * A link that serves a published copy (`frozen_review_view`) is refused every
 * document command, so a frozen Commenter is never offered a cut to suggest,
 * and a refusal that still arrives files no Needs attention row. A live
 * Commenter keeps Suggest a cut.
 */

const SIZES: { name: string; options: BrowserContextOptions }[] = [
  { name: "desktop", options: { viewport: { width: 1280, height: 800 } } },
  {
    name: "phone",
    options: { viewport: { width: 390, height: 844 }, hasTouch: true },
  },
];

const PUBLISHED_COPY =
  "This version is a published copy. Ask the host for the latest version to do that.";

const PUBLISHED_HINT =
  "You can comment on this published copy. The host decides.";
const LIVE_HINT = "You can comment and suggest cuts. The host decides.";

const script = (page: Page) => page.getByRole("region", { name: "Script" });
const word = (page: Page, text: string) =>
  script(page).getByRole("button", { name: text, exact: true });
const bar = (page: Page) =>
  page.getByRole("toolbar", { name: /^Selection actions$/ });
const attention = (page: Page) =>
  page.getByRole("group", { name: /^Needs attention/ });
const isDocumentCommand = (request: Request) =>
  request.method() === "POST" && /\/daw\/document\/command/.test(request.url());

async function withLink(
  browser: Parameters<typeof withBrowserPages>[0],
  options: BrowserContextOptions,
  role: ReviewShareRole,
  frozen: boolean,
  run: (
    guest: Page,
    token: string,
    host: Page,
    projectPath: string,
  ) => Promise<void>,
) {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [{}, options], async ([host, guest]) => {
      await openHostShare(host!, projectPath);
      const token = await createReviewShare(host!, projectPath, role, {
        frozen,
      });
      await run(guest!, token, host!, projectPath);
    });
  });
}

async function clockSec(page: Page): Promise<number> {
  return parseTimecodeSec(await page.locator(".sys-player-now").innerText());
}

async function totalSec(page: Page): Promise<number> {
  const raw = await page.locator(".sys-player-total").innerText();
  return parseTimecodeSec(raw.replace(/^\s*\/\s*/, ""));
}

for (const { name, options } of SIZES) {
  test.describe(`a frozen link on ${name}`, () => {
    test("an unavailable published version shows the recovery cover", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "viewer",
        true,
        async (guest, token, _host, projectPath) => {
          const bootstrapPath = `/api/review/${token}/project`;
          const valid = await guest.request.get(bootstrapPath);
          expect(valid.ok()).toBe(true);
          const published = (await valid.json()) as {
            frozen_review_view: boolean;
            review_version: { id: string };
          };
          expect(published.frozen_review_view).toBe(true);
          await unlink(
            join(
              dirname(projectPath),
              "artifacts",
              "review",
              published.review_version.id,
              "timeline.json",
            ),
          );

          const [refused] = await Promise.all([
            guest.waitForResponse(
              (response) => new URL(response.url()).pathname === bootstrapPath,
            ),
            guest.goto(`/r/${token}`),
          ]);
          expect(refused.status()).toBe(409);
          expect(refused.headers()["x-sharecut-error-code"]).toBe(
            "frozen_review_view_unavailable",
          );
          await expect(
            guest.getByRole("heading", {
              name: "This published version isn't available",
            }),
          ).toBeVisible();
          await expect(
            guest.getByText(
              "Ask the host to publish a new mix and send a new link.",
            ),
          ).toBeVisible();
          await expect(
            guest.getByRole("button", { name: /retry|try now/i }),
          ).toHaveCount(0);
          await expect(guest.locator(".stage-frame--guest")).toHaveCount(0);
          await expectReadingSurfaceAxeClean(guest);
        },
      );
    });

    test("a Commenter selects words and is offered Comment, never Suggest a cut", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        true,
        async (guest, token) => {
          const sent: string[] = [];
          guest.on("request", (request) => {
            if (isDocumentCommand(request))
              sent.push(request.postDataJSON()?.type);
          });
          await openGuestShare(guest, token);
          await expect(guest.locator(".sys-role-hint [role=note]")).toHaveText(
            PUBLISHED_HINT,
          );
          await guest.getByRole("button", { name: "Dismiss hint" }).click();
          expect(
            await guest.evaluate(() => [
              localStorage.getItem("sharecut.roleHintSeen.publishedCommenter"),
              localStorage.getItem("sharecut.roleHintSeen.commenter"),
            ]),
          ).toEqual(["1", null]);
          await selectWord(guest, word(guest, "uncle").first());
          await expect(
            bar(guest).getByRole("button", { name: "Comment" }),
          ).toBeVisible();
          await expect(bar(guest).getByRole("button")).toHaveCount(1);
          await expect(
            guest.getByRole("button", { name: "Suggest a cut" }),
          ).toHaveCount(0);
          if (name === "desktop") {
            await expect(
              script(guest).getByText("Published copy · you can comment"),
            ).toBeVisible();
          }
          await guest
            .getByRole("button", {
              name: "Commands and shortcuts",
              exact: true,
            })
            .click();
          const search = guest.getByRole("combobox", {
            name: "Search commands",
          });
          for (const query of ["cut", "mute"]) {
            await search.fill(query);
            await expect(
              guest.getByRole("option", {
                name: new RegExp(`${query} selected range`, "i"),
              }),
            ).toHaveCount(0);
          }
          expect(sent.filter((type) => type === "EditSelectedRange")).toEqual(
            [],
          );
        },
      );
    });

    test("a first-visit Commenter hears the published sentence in the status region, never the live one", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        true,
        async (guest, token) => {
          await openGuestShare(guest, token);
          const status = guest.getByRole("status").filter({
            hasText: /The host decides/,
          });
          await expect(status).toHaveCount(1);
          await expect(status).toHaveText(PUBLISHED_HINT);
          await expect(
            guest.getByRole("status").filter({ hasText: "suggest cuts" }),
          ).toHaveCount(0);
          await expect(status).toHaveText(PUBLISHED_HINT);
          expect(
            await guest.locator("[role=status]").allTextContents(),
          ).not.toContain(LIVE_HINT);
        },
      );
    });

    test("a first-visit live Commenter hears the live sentence in the status region", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token) => {
          await openGuestShare(guest, token);
          const status = guest.getByRole("status").filter({
            hasText: /The host decides/,
          });
          await expect(status).toHaveCount(1);
          await expect(status).toHaveText(LIVE_HINT);
          await expect(
            guest.getByRole("status").filter({ hasText: "published copy" }),
          ).toHaveCount(0);
        },
      );
    });

    test("a refusal that still arrives is answered inline and files no Needs attention row", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token) => {
          await openGuestShare(guest, token);
          await guest.route("**/daw/document/command**", (route) =>
            route.fulfill({
              status: 403,
              contentType: "application/json",
              headers: { "X-Sharecut-Error-Code": "frozen_review_view" },
              body: JSON.stringify({ detail: PUBLISHED_COPY }),
            }),
          );
          await selectWord(guest, word(guest, "uncle").first());
          await bar(guest)
            .getByRole("button", { name: "Suggest a cut" })
            .click();
          await expect(guest.getByText(PUBLISHED_COPY).first()).toBeVisible();
          await expect(attention(guest)).toHaveCount(0);
        },
      );
    });

    test("a live Commenter still sees Suggest a cut", async ({ browser }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token) => {
          await openGuestShare(guest, token);
          await expect(guest.locator(".sys-role-hint [role=note]")).toHaveText(
            LIVE_HINT,
          );
          await selectWord(guest, word(guest, "uncle").first());
          await expect(
            bar(guest).getByRole("button", { name: "Suggest a cut" }),
          ).toBeVisible();
        },
      );
    });

    test("a Viewer has no selection bar", async ({ browser }) => {
      await withLink(browser, options, "viewer", true, async (guest, token) => {
        await openGuestShare(guest, token);
        await pressWordThatCannotSelect(guest, word(guest, "uncle").first());
        await expect(bar(guest)).toHaveCount(0);
      });
    });

    test("an unpinned Commenter's playhead anchors across a live upstream host ripple cut", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token, host, projectPath) => {
          await openGuestShare(guest, token);
          const initialTotal = await totalSec(guest);
          const forward = guest.getByRole("button", {
            name: "Forward 15 seconds",
          });
          await forward.click();
          await forward.click();
          await expect.poll(() => clockSec(guest)).toBe(30);

          const waived = await waiveRefineGate(
            host,
            "e2e 5315 playhead anchor",
            projectPath,
          );
          expect(waived.ok(), await waived.text()).toBe(true);
          await postDocumentCommand(
            host,
            "e2e-5315-cut",
            "CutRange",
            { mode: "ripple", start: 2, end: 7 },
            projectPath,
          );

          await expect
            .poll(async () => initialTotal - (await totalSec(guest)))
            .toBeGreaterThan(4);
          const removed = initialTotal - (await totalSec(guest));
          await expect
            .poll(async () =>
              Math.abs((await clockSec(guest)) - (30 - removed)),
            )
            .toBeLessThan(0.5);
        },
      );
    });

    test("an unpinned Commenter can suggest a cut, see it in Your suggestions, and filter to Suggestions", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token, host, projectPath) => {
          await openGuestShare(guest, token);
          await postDocumentCommand(
            host,
            "e2e-5315-comment",
            "AddComment",
            {
              body: "Check pacing here",
              author: "Host",
              timeline_start: 12,
            },
            projectPath,
          );

          await selectWord(guest, word(guest, "uncle").first());
          const sent = guest.waitForResponse(
            (res) =>
              isDocumentCommand(res.request()) &&
              res.request().postDataJSON()?.type === "EditSelectedRange",
          );
          await bar(guest)
            .getByRole("button", { name: "Suggest a cut" })
            .click();
          expect((await sent).ok()).toBe(true);

          const queueHost =
            name === "phone"
              ? await (async () => {
                  await guest.locator("button.gl-row").click();
                  return guest.getByRole("dialog", { name: "Comments" });
                })()
              : guest;

          await expect(
            queueHost.getByRole("region", { name: "Your suggestions" }),
          ).toBeVisible();
          const filterGroup = queueHost.getByRole("group", { name: "Filter" });
          const suggestionsPill = filterGroup.getByRole("button", {
            name: /^Suggestions/,
          });
          await expect(suggestionsPill).toBeVisible();
          await suggestionsPill.click();
          await expect(
            queueHost.getByRole("region", { name: "Your suggestions" }),
          ).toBeVisible();
          await expect(
            queueHost.getByRole("region", { name: "Comments" }),
          ).toHaveCount(0);
        },
      );
    });
  });
}

const FOCUS_WITHIN_MS = 60_000;
const FOCUS_TEST_TIMEOUT_MS = 240_000;

async function activeIsHeaderControl(page: Page) {
  return page.evaluate(() => {
    const active = document.activeElement;
    return (
      active !== null &&
      active !== document.body &&
      active.closest(".sys-app-header") !== null &&
      active.closest(".sys-save") === null
    );
  });
}

for (const { name, options } of SIZES) {
  for (const role of ["viewer", "commenter"] as const) {
    for (const how of ["Close", "Escape"] as const) {
      test(`a ${role} on ${name} keeps focus in the header when ${how} closes the popover after the state turned saved`, async ({
        browser,
      }) => {
        test.setTimeout(FOCUS_TEST_TIMEOUT_MS);
        await withLink(browser, options, role, false, async (guest, token) => {
          await openGuestShare(guest, token);
          const pattern = `**/api/review/${token}/**`;
          const refuse = (route: import("@playwright/test").Route) =>
            route.abort("connectionrefused");
          await guest.route(pattern, refuse);
          const light = guest.locator(".sys-save-btn");
          await expect(light).toBeVisible({ timeout: FOCUS_WITHIN_MS });
          await light.focus();
          await guest.keyboard.press("Enter");
          const dialog = guest.getByRole("dialog");
          await expect(dialog).toBeVisible();
          await guest.unroute(pattern, refuse);
          await expect(dialog).toContainText("All changes saved", {
            timeout: FOCUS_WITHIN_MS,
          });
          await expect(dialog).toBeVisible();
          if (how === "Close") {
            await dialog.getByRole("button", { name: "Close" }).click();
          } else {
            await guest.keyboard.press("Escape");
          }
          await expect(dialog).toHaveCount(0);
          await expect(light).toHaveCount(0);
          expect(await activeIsHeaderControl(guest)).toBe(true);
        });
      });
    }
  }
}

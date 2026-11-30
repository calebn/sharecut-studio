import {
  type BrowserContextOptions,
  expect,
  type Page,
  type Request,
  test,
} from "@playwright/test";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
  type ReviewShareRole,
} from "./shareNavigation";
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
  page.getByRole("group", { name: /^Selection actions$/ });
const attention = (page: Page) =>
  page.getByRole("group", { name: /^Needs attention/ });
const isDocumentCommand = (request: Request) =>
  request.method() === "POST" && /\/daw\/document\/command/.test(request.url());

async function withLink(
  browser: Parameters<typeof withBrowserPages>[0],
  options: BrowserContextOptions,
  role: ReviewShareRole,
  frozen: boolean,
  run: (guest: Page, token: string, host: Page) => Promise<void>,
) {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(browser, [{}, options], async ([host, guest]) => {
      await openHostShare(host!, projectPath);
      const token = await createReviewShare(host!, projectPath, role, {
        frozen,
      });
      await run(guest!, token, host!);
    });
  });
}

for (const { name, options } of SIZES) {
  test.describe(`a frozen link on ${name}`, () => {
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
          await word(guest, "uncle").first().click();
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
          await guest.getByRole("button", { name: "Palette" }).click();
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
          // Settled: nothing swaps it for the live sentence a beat later.
          await guest.waitForTimeout(500);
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
          await word(guest, "uncle").first().click();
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
          await word(guest, "uncle").first().click();
          await expect(
            bar(guest).getByRole("button", { name: "Suggest a cut" }),
          ).toBeVisible();
        },
      );
    });

    test("a Viewer has no selection bar", async ({ browser }) => {
      await withLink(browser, options, "viewer", true, async (guest, token) => {
        await openGuestShare(guest, token);
        await word(guest, "uncle").first().click();
        await expect(bar(guest)).toHaveCount(0);
      });
    });
  });
}

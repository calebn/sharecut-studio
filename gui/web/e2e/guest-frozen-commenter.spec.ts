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

const FROZEN_HINT = "You can comment on this published copy. The host decides.";
const LIVE_HINT = "You can comment and suggest cuts. The host decides.";
const NOTE = ".sys-role-hint [role=note]";

/** The first-visit bubble fits: nothing of it is clipped, it stays in the window and above the first transcript line. */
const hintFit = (page: Page) =>
  page.evaluate((selector) => {
    const note = document.querySelector<HTMLElement>(selector);
    const sentence = note?.querySelector<HTMLElement>(":scope > span");
    if (!note || !sentence) throw new Error("the hint is not on the page");
    const n = note.getBoundingClientRect();
    const first = document.querySelector(".sys-script-word");
    return {
      clipped:
        note.scrollWidth > note.clientWidth + 1 ||
        note.scrollHeight > note.clientHeight + 1 ||
        sentence.scrollWidth > sentence.clientWidth + 1,
      inWindow: n.left >= 0 && n.right <= window.innerWidth,
      firstLineTop: first?.getBoundingClientRect().top ?? null,
      noteBottom: n.bottom,
    };
  }, NOTE);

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
          await word(guest, "uncle").first().click();
          await expect(
            bar(guest).getByRole("button", { name: "Suggest a cut" }),
          ).toBeVisible();
        },
      );
    });

    test("a first-visit Commenter is told the copy takes comments", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        true,
        async (guest, token) => {
          await openGuestShare(guest, token);
          await expect(guest.locator(NOTE)).toHaveText(
            new RegExp(FROZEN_HINT.replace(/\./g, "\\.")),
          );
          await expect(guest.locator(NOTE)).not.toContainText("suggest");
          await expect(guest.locator(".sys-script-word").first()).toBeVisible();
          const fit = await hintFit(guest);
          expect(fit.clipped).toBe(false);
          expect(fit.inWindow).toBe(true);
          const spoken = (text: string) =>
            guest.getByRole("status").filter({ hasText: text });
          await expect(spoken(FROZEN_HINT)).toHaveCount(1);
          await expect(spoken(LIVE_HINT)).toHaveCount(0);
          expect(fit.firstLineTop).not.toBeNull();
          expect(fit.noteBottom).toBeLessThanOrEqual(fit.firstLineTop ?? 0);
        },
      );
    });

    test("the first-visit hint fits at 320 px and at 200% text", async ({
      browser,
    }) => {
      test.skip(name !== "phone", "the 320 px window is its own size");
      await withLink(
        browser,
        { viewport: { width: 320, height: 568 }, hasTouch: true },
        "commenter",
        true,
        async (guest, token) => {
          await openGuestShare(guest, token);
          await expect(guest.locator(NOTE)).toContainText(FROZEN_HINT);
          for (const rootPx of [16, 32]) {
            await guest.evaluate((px) => {
              document.documentElement.style.fontSize = `${px}px`;
            }, rootPx);
            await guest.evaluate(
              () =>
                new Promise((done) =>
                  requestAnimationFrame(() => requestAnimationFrame(done)),
                ),
            );
            const fit = await hintFit(guest);
            expect(fit.clipped, `root ${rootPx}px`).toBe(false);
            expect(fit.inWindow, `root ${rootPx}px`).toBe(true);
          }
        },
      );
    });

    test("a first-visit live Commenter keeps the live sentence", async ({
      browser,
    }) => {
      await withLink(
        browser,
        options,
        "commenter",
        false,
        async (guest, token) => {
          await openGuestShare(guest, token);
          await expect(guest.locator(NOTE)).toContainText(LIVE_HINT);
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

import { expect, type Locator, type Page, test } from "@playwright/test";
import { deferred } from "../src/test/deferred";
import { expectPageAxeClean } from "./axe";
import { SIZES, withGuestLink } from "./guestLink";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openPanel, reloadProject } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

const TOUCH_MIN = 44;

const PHONES = [
  { name: "portrait", width: 390, height: 844 },
  { name: "landscape", width: 844, height: 390 },
  { name: "narrow", width: 320, height: 568 },
  { name: "keyboard-open", width: 390, height: 340 },
] as const;

async function expectTouchTarget(control: Locator) {
  const box = await control.boundingBox();
  expect(box).not.toBeNull();
  expect(box?.height ?? 0).toBeGreaterThanOrEqual(TOUCH_MIN - 0.5);
  expect(box?.width ?? 0).toBeGreaterThanOrEqual(TOUCH_MIN - 0.5);
}

/** The Review stage scrolls its panel, so bring the control up, then check it is whole. */
async function expectInView(control: Locator) {
  await control.scrollIntoViewIfNeeded();
  await expect(control).toBeInViewport({ ratio: 1 });
}

async function expectNoHorizontalScroll(page: Page, width: number) {
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(width);
}

async function hostComments(host: Page, count: number): Promise<string[]> {
  await reloadProject(host);
  await openPanel(host, "comments");
  const rows = host.locator('.sys-queue-row[data-kind="comment"]');
  await expect(rows).toHaveCount(count);
  // The author is on the card's heading, so open each row to read it.
  const texts: string[] = [];
  for (let i = 0; i < count; i += 1) {
    await rows.nth(i).getByRole("button").click();
    const heading = host.getByRole("heading", { level: 2 });
    await expect(heading).toContainText("Comment from");
    texts.push(`${await heading.innerText()} ${await rows.nth(i).innerText()}`);
  }
  return texts;
}

function composer(guest: Page): Locator {
  return guest.locator(".rv-compose");
}

/** The phone shell (767 px and narrower) opens the composer from the dock's Comment button. */
const onPhoneShell = (size: { width: number }) => size.width <= 767;

async function openComposer(guest: Page, size: { width: number }) {
  if (!onPhoneShell(size)) return;
  await guest.getByRole("button", { name: /^Comment at/ }).tap();
  await expect(composer(guest)).toBeVisible();
}

async function expectPosted(
  guest: Page,
  size: { width: number },
  field: Locator,
) {
  if (onPhoneShell(size)) {
    await expect(composer(guest)).toHaveCount(0);
    await openComposer(guest, size);
  }
  await expect(field).toHaveValue("");
}

const POST = { name: "Post", exact: true } as const;

function fields(dock: Locator) {
  return {
    field: dock.getByRole("textbox", { name: "Comment", exact: true }),
    name: dock.getByRole("textbox", { name: "Your name" }),
    known: dock.locator(".sys-composer-as"),
    post: dock.getByRole("button", POST),
  };
}

async function reached(control: Locator): Promise<boolean> {
  return control.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(
      r.left + r.width / 2,
      r.top + r.height / 2,
    );
    return hit !== null && el.contains(hit);
  });
}

async function withGuest(
  browser: import("@playwright/test").Browser,
  size: { width: number; height: number },
  run: (guest: Page, host: Page, dock: Locator, token: string) => Promise<void>,
  colorScheme: "light" | "dark" = "light",
) {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [
        {},
        {
          viewport: size,
          colorScheme,
          reducedMotion: "reduce",
          hasTouch: true,
          isMobile: true,
        },
      ],
      async ([host, guest]) => {
        await openHostShare(host, projectPath);
        const token = await createReviewShare(host, projectPath, "commenter");
        await openGuestShare(guest, token);
        await openComposer(guest, size);
        await run(guest, host, composer(guest), token);
      },
    );
  });
}

async function withNamedGuest(
  browser: import("@playwright/test").Browser,
  size: { width: number; height: number },
  who: string,
  run: (guest: Page, dock: Locator) => Promise<void>,
  colorScheme: "light" | "dark" = "light",
) {
  await withGuest(
    browser,
    size,
    async (guest, _host, dock) => {
      const { field, name, post } = fields(dock);
      await field.fill("First");
      await name.fill(who);
      await post.tap();
      await expectPosted(guest, size, field);
      await expect(fields(dock).known).toContainText(who);
      await run(guest, dock);
    },
    colorScheme,
  );
}

for (const theme of ["light", "dark"] as const) {
  for (const phone of PHONES) {
    test(`a phone guest names themselves with the first comment: ${phone.name} ${phone.width}x${phone.height} ${theme}`, async ({
      browser,
    }) => {
      await withGuest(
        browser,
        phone,
        async (guest, host, dock) => {
          const { field, name, post } = fields(dock);
          await field.tap();
          await field.fill("Loved the intro");
          await expect(name).toBeVisible();
          await expectInView(name);
          await expectInView(post);
          await expectTouchTarget(post);
          expect(
            (await name.boundingBox())?.height ?? 0,
          ).toBeGreaterThanOrEqual(TOUCH_MIN - 0.5);
          expect(
            await name.evaluate((el) => getComputedStyle(el).fontSize),
          ).toBe("16px");
          await expectNoHorizontalScroll(guest, phone.width);
          await expectPageAxeClean(guest);
          await guest.screenshot({
            path: test
              .info()
              .outputPath(
                `name-prompt-${phone.name}-${phone.width}x${phone.height}-${theme}.png`,
              ),
          });

          await name.fill("Riley Okafor");
          await post.tap();
          await expectPosted(guest, phone, field);
          await expect(fields(dock).known).toContainText("Riley Okafor");
          await expectNoHorizontalScroll(guest, phone.width);

          const rows = await hostComments(host, 1);
          expect(rows[0]).toContain("Riley Okafor");
          expect(rows[0]).not.toContain("Guest");

          await guest.reload();
          await openComposer(guest, phone);
          await expect(fields(dock).known).toContainText("Riley Okafor");
          await field.tap();
          await field.fill("Second note");
          await post.tap();
          await expectPosted(guest, phone, field);
          await expect(fields(dock).known).toContainText("Riley Okafor");
        },
        theme,
      );
    });
  }
}

test("a phone guest can post anonymously, save a name, and fall back to it later", async ({
  browser,
}) => {
  await withGuest(
    browser,
    { width: 390, height: 844 },
    async (guest, host, dock, token) => {
      const size = { width: 390 };
      const { field, name, post } = fields(dock);
      await field.fill("Anonymous note");
      await post.tap();
      await expectPosted(guest, size, field);
      await expect(name).toHaveValue("");

      await name.fill("Alex");
      await field.fill("Named note");
      await post.tap();
      await expectPosted(guest, size, field);

      await openGuestShare(guest, token);
      await openComposer(guest, size);
      await expect(fields(dock).known).toContainText("Alex");
      await dock.getByRole("button", { name: /Change name/ }).tap();
      await name.fill("");
      await field.fill("Note with a cleared name field");
      await post.tap();
      await expectPosted(guest, size, field);
      await expect(fields(dock).known).toContainText("Alex");
      await expect(name).toHaveCount(0);

      const rows = await hostComments(host, 3);
      expect(rows.find((row) => row.includes("Anonymous note"))).toContain(
        "Guest",
      );
      expect(rows.find((row) => row.includes("Named note"))).toContain("Alex");
      expect(
        rows.find((row) => row.includes("Note with a cleared name field")),
      ).toContain("Alex");
    },
  );
});

const DOCK_SIZES = [
  { width: 390, height: 340 },
  { width: 320, height: 300 },
  { width: 667, height: 375 },
  { width: 568, height: 320 },
  { width: 320, height: 568 },
] as const;

for (const size of DOCK_SIZES) {
  const label = `${size.width}x${size.height}`;

  test(`the name field and Post stay uncovered with the comment field focused, at ${label}`, async ({
    browser,
  }) => {
    await withGuest(browser, size, async (guest, _host, dock) => {
      const { field, name, post } = fields(dock);
      await field.focus();
      await field.fill("Keyboard note");
      for (const control of [name, post]) {
        await expectInView(control);
        expect(await reached(control)).toBe(true);
      }
      await expectNoHorizontalScroll(guest, size.width);
    });
  });

  test(`a named guest keeps Post whole and uncovered, field focused or not, at ${label}`, async ({
    browser,
  }) => {
    await withNamedGuest(browser, size, "Riley", async (guest, dock) => {
      const { field, post } = fields(dock);
      for (const focused of [false, true]) {
        if (focused) {
          await field.focus();
          await field.fill("Typing");
        } else if (size.height < 360) continue;
        await expectInView(post);
        await expect
          .poll(() => reached(post), { message: "covered" })
          .toBe(true);
      }
      await expectNoHorizontalScroll(guest, size.width);
    });
  });

  test(`a 40-character unbroken name stays inside the composer, at ${label}`, async ({
    browser,
  }) => {
    await withNamedGuest(browser, size, "W".repeat(40), async (guest, dock) => {
      await expectNoHorizontalScroll(guest, size.width);
      expect(
        await dock.evaluate((el) => el.scrollWidth <= el.clientWidth),
        "composer scrolls sideways",
      ).toBe(true);
      const panel = await dock.boundingBox();
      const input = await fields(dock).known.boundingBox();
      expect(panel).not.toBeNull();
      expect(input).not.toBeNull();
      if (panel && input) {
        expect(input.x + input.width).toBeLessThanOrEqual(
          panel.x + panel.width + 0.5,
        );
      }
    });
  });
}

for (const size of [
  { width: 667, height: 375 },
  { width: 568, height: 320 },
]) {
  test(`a failed post shows its alert full width and Post stays reachable at ${size.width}x${size.height}`, async ({
    browser,
  }) => {
    await withNamedGuest(browser, size, "Riley", async (guest, dock) => {
      const { field, post } = fields(dock);
      await guest.route(/\/comments(\?|$)/, (route) =>
        route.request().method() === "POST"
          ? route.fulfill({
              status: 500,
              contentType: "application/json",
              body: JSON.stringify({
                detail: "The server could not save this comment right now.",
              }),
            })
          : route.continue(),
      );
      await field.fill("Will fail");
      await post.tap();
      const alert = dock.getByRole("alert");
      await expect(alert).toBeVisible();
      const alertBox = await alert.boundingBox();
      const dockBox = await dock.boundingBox();
      expect(alertBox).not.toBeNull();
      expect(dockBox).not.toBeNull();
      if (alertBox && dockBox) {
        expect(alertBox.width).toBeGreaterThan(dockBox.width * 0.75);
      }
      await post.scrollIntoViewIfNeeded();
      await expectInView(post);
      await expect(field).toHaveValue("Will fail");
    });
  });
}

test("a real server refusal keeps the phone comment draft available to retry", async ({
  browser,
}) => {
  const size = { width: 390, height: 844 };
  await withNamedGuest(browser, size, "Riley", async (guest, dock) => {
    const { field, post } = fields(dock);
    // One character beyond the server's review comment limit.
    const draft = "a".repeat(8_001);
    const commentResponse = () =>
      guest.waitForResponse(
        (response) =>
          response.request().method() === "POST" &&
          new URL(response.url()).pathname.endsWith("/comments"),
      );

    await field.fill(draft);
    const refused = commentResponse();
    await post.tap();
    expect((await refused).status()).toBe(422);
    await expect(dock.getByRole("alert")).toBeVisible();
    await expect(field).toHaveValue(draft);
    await expect(post).toBeEnabled();
    await expectInView(post);

    await field.fill("A shorter comment");
    const accepted = commentResponse();
    await post.tap();
    const response = await accepted;
    expect(response.ok()).toBe(true);
    expect((await response.json()).comment.body).toBe("A shorter comment");
    await expectPosted(guest, size, field);
  });
});

test("a phone guest meets no text field until Comment is tapped, and no name field until then", async ({
  browser,
}) => {
  await withShareableProject(async (projectPath) => {
    await withBrowserPages(
      browser,
      [
        {},
        {
          viewport: { width: 390, height: 844 },
          reducedMotion: "reduce",
          hasTouch: true,
          isMobile: true,
        },
      ],
      async ([host, guest]) => {
        await openHostShare(host, projectPath);
        const token = await createReviewShare(host, projectPath, "commenter");
        await openGuestShare(guest, token);
        await expect(
          guest.getByRole("button", { name: /^Comment at/ }),
        ).toBeVisible();
        await expect(guest.getByRole("textbox")).toHaveCount(0);
        await guest.getByRole("button", { name: /^Comment at/ }).tap();
        await expect(
          guest.getByRole("textbox", { name: "Your name" }),
        ).toBeVisible();
        await expect(
          guest.getByRole("textbox", { name: "Comment", exact: true }),
        ).toBeFocused();
      },
    );
  });
});

test("a phone guest's Comment is drawn off, like Play, until the project loads", async ({
  browser,
}) => {
  await withGuestLink(browser, SIZES[0], async (guest, token) => {
    const project = deferred<void>();
    await guest.routeWebSocket(/\/daw\/ws/, async (ws) => {
      await project.promise;
      ws.connectToServer();
    });
    await guest.route(
      `**/api/review/${token}/daw/document/state*`,
      async (route) => {
        await project.promise;
        await route.fallback();
      },
    );
    await guest.goto(`/r/${token}`);
    const comment = guest.getByRole("button", { name: /^Comment at/ });
    const play = guest.getByRole("button", { name: "Play", exact: true });
    await expect(comment).toHaveAttribute("aria-disabled", "true");
    await expect(play).toHaveCSS("opacity", "0.4");
    await expect(comment).toHaveCSS("opacity", "0.4");
    project.resolve();
    await expect(comment).not.toHaveAttribute("aria-disabled");
    await expect(comment).toHaveCSS("opacity", "1");
  });
});

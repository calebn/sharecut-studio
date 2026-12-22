import {
  type Browser,
  expect,
  type Locator,
  type Page,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { followPill, openPeopleMenu, rightFolded } from "./follow";
import { DEAD_TITLE, revokeLink } from "./guestLink";
import { withShareableProject } from "./shareableProject";
import {
  createReviewShare,
  openGuestShare,
  openHostShare,
} from "./shareNavigation";
import { openProjectDialog, openProjectMenu } from "./stageNav";
import { withBrowserPages } from "./twoBrowserPages";

const DESKTOP = { width: 1440, height: 900 };
const PHONE = { width: 390, height: 844 };
const ROLE_WORDS = /Editor|Commenter|Viewer/;
const REVOKE_TIMEOUT_MS = 40_000;
const GUEST_NAME_KEY = "podcast-mcp-guest-comment-name";
const LONG_NAME = "Wolfeschlegelsteinhausenbergerdorffvoraltern".slice(0, 40);

function faceNamed(page: Page, name: RegExp): Locator {
  return page
    .locator(".avatar-header .avatar-face")
    .and(page.getByRole("button", { name }));
}

async function faceLabels(page: Page): Promise<string[]> {
  return page
    .locator(".avatar-header .avatar-face")
    .evaluateAll((faces) =>
      faces.map((el) => el.getAttribute("aria-label") ?? ""),
    );
}

async function personNames(page: Page): Promise<Record<string, string>> {
  const faces = await page
    .locator(".avatar-header .avatar-face")
    .evaluateAll((els) =>
      els.map((el) => [
        el.getAttribute("data-person") ?? "",
        el.getAttribute("aria-label") ?? "",
      ]),
    );
  return Object.fromEntries(
    faces.map(([id, label]) => [id, nameOf(label ?? "")]),
  );
}

function nameOf(label: string): string {
  return label.split(",")[0] ?? "";
}

async function recordStatusText(page: Page): Promise<void> {
  await page.evaluate(() => {
    const log: string[] = [];
    (window as unknown as { __statusLog: string[] }).__statusLog = log;
    const note = (node: Node) => {
      const el = node instanceof Element ? node : node.parentElement;
      const region = el?.closest("[role=status], [aria-live]");
      const text = region?.textContent?.trim();
      if (text) log.push(text);
    };
    new MutationObserver((records) => {
      for (const record of records) {
        note(record.target);
        record.addedNodes.forEach(note);
      }
    }).observe(document.body, {
      subtree: true,
      childList: true,
      characterData: true,
    });
  });
}

async function statusTextSeen(page: Page, text: string): Promise<boolean> {
  return page.evaluate(
    (wanted) =>
      (
        (window as unknown as { __statusLog?: string[] }).__statusLog ?? []
      ).some((entry) => entry.includes(wanted)),
    text,
  );
}

async function expectCardFits(card: Locator, width: number): Promise<void> {
  const fit = await card.evaluate((el) => {
    const popup = el.closest(".ui-menu-popup") ?? el;
    const rects = [el, popup].map((node) => node.getBoundingClientRect());
    const clipped = [el, ...el.querySelectorAll("*")]
      .filter(
        (node) =>
          node.scrollWidth > node.clientWidth + 1 &&
          !(
            node.matches(".avatar-card-name") &&
            getComputedStyle(node).textOverflow === "ellipsis"
          ),
      )
      .map((node) => node.className);
    return { rects: rects.map((r) => [r.left, r.right]), clipped };
  });
  for (const [left, right] of fit.rects) {
    expect(left).toBeGreaterThanOrEqual(0);
    expect(right).toBeLessThanOrEqual(width);
  }
  expect(fit.clipped).toEqual([]);
}

async function withRoleGuests<T>(
  browser: Pick<Browser, "newContext">,
  run: (ctx: {
    host: Page;
    editor: Page;
    commenter: Page;
    viewer: Page;
    projectPath: string;
    tokens: { editor: string; commenter: string; viewer: string };
  }) => Promise<T>,
): Promise<T> {
  return withShareableProject(async (projectPath) =>
    withBrowserPages(
      browser,
      [DESKTOP, DESKTOP, DESKTOP, DESKTOP].map((viewport) => ({ viewport })),
      async ([host, editor, commenter, viewer]) => {
        await openHostShare(host as Page, projectPath);
        const tokens = {
          editor: await createReviewShare(host as Page, projectPath, "editor"),
          commenter: await createReviewShare(
            host as Page,
            projectPath,
            "commenter",
          ),
          viewer: await createReviewShare(host as Page, projectPath, "viewer"),
        };
        await openGuestShare(editor as Page, tokens.editor);
        await expect(faceNamed(host as Page, /^Guest, Editor/)).toBeVisible({
          timeout: 15_000,
        });
        await openGuestShare(commenter as Page, tokens.commenter);
        await expect(
          faceNamed(host as Page, /^Guest 2, Commenter/),
        ).toBeVisible({ timeout: 15_000 });
        await openGuestShare(viewer as Page, tokens.viewer);
        await expect(faceNamed(host as Page, /^Guest 3, Viewer/)).toBeVisible({
          timeout: 15_000,
        });
        return run({
          host: host as Page,
          editor: editor as Page,
          commenter: commenter as Page,
          viewer: viewer as Page,
          projectPath,
          tokens,
        });
      },
    ),
  );
}

test.describe("people show each guest's link role", () => {
  test("host cards and palette read Editor, Commenter and Viewer with numbered Guests", async ({
    browser,
  }) => {
    test.setTimeout(150_000);
    await withRoleGuests(browser, async ({ host }) => {
      const viewerFace = faceNamed(host, /^Guest 3, Viewer/);
      const menu = await openPeopleMenu(host, viewerFace);
      await expect(menu).toContainText("Guest ·3");
      await expect(menu).toContainText(/Viewer · /);
      await host.keyboard.press("Escape");
      await expect(menu).toBeHidden();

      await openProjectDialog(host, "palette");
      const people = host
        .getByRole("dialog", { name: "Commands and shortcuts", exact: true })
        .getByRole("group", { name: "People", exact: true });
      await expect(
        people.getByRole("option", { name: /Guest.*Editor/ }).first(),
      ).toBeVisible();
      await expect(
        people.getByRole("option", { name: /Guest 2.*Commenter/ }).first(),
      ).toBeVisible();
      const third = people
        .getByRole("option", { name: /Guest 3.*Viewer/ })
        .first();
      await expect(third).toBeVisible();
      await expect(third.locator(".command-palette-label")).toContainText(
        "Guest ·3",
      );
      await host.keyboard.press("Escape");
      await expectPageAxeClean(host);
    });
  });

  test("following Guest ·3 reads the same in the pill, the live region and the speed reason", async ({
    browser,
  }) => {
    test.setTimeout(150_000);
    await withRoleGuests(browser, async ({ host }) => {
      const menu = await openPeopleMenu(
        host,
        faceNamed(host, /^Guest 3, Viewer/),
      );
      await recordStatusText(host);
      await menu.getByRole("menuitem", { name: "Follow", exact: true }).click();
      await expect(followPill(host)).toContainText("Following Guest ·3");
      await expect
        .poll(() => statusTextSeen(host, "Following Guest 3"), {
          timeout: 10_000,
        })
        .toBe(true);
      await expect(
        host.getByRole("button", { name: "Stop following Guest 3" }).first(),
      ).toBeVisible();
      await expect(
        host.getByText("Following Guest ·3. Speed follows them.").first(),
      ).toBeAttached();
      await host
        .getByRole("button", { name: "Stop following Guest 3" })
        .first()
        .click();
      await expect(followPill(host)).toHaveCount(0);
    });
  });

  test("a Commenter guest sees Guest and Host, an Editor guest sees roles", async ({
    browser,
  }) => {
    test.setTimeout(150_000);
    await withRoleGuests(browser, async ({ editor, commenter, viewer }) => {
      await expect(faceNamed(commenter, /^Host(,|$)/)).toBeVisible({
        timeout: 15_000,
      });
      await expect
        .poll(async () => (await faceLabels(commenter)).length, {
          timeout: 15_000,
        })
        .toBe(3);
      const seen = await faceLabels(commenter);
      expect(seen.some((label) => /^Guest(,|$)/.test(label))).toBe(true);
      expect(seen.some((label) => /^Guest 3(,|$)/.test(label))).toBe(true);
      expect(
        seen.filter((label) => /Guest, Guest|Host, Host/.test(label)),
      ).toEqual([]);
      expect(seen.filter((label) => ROLE_WORDS.test(label))).toEqual([]);
      expect(
        (await faceLabels(viewer)).filter((l) => ROLE_WORDS.test(l)),
      ).toEqual([]);

      await expect(faceNamed(editor, /^Guest 2, Commenter/)).toBeVisible({
        timeout: 15_000,
      });
      await expect(faceNamed(editor, /^Guest 3, Viewer/)).toBeVisible();
      await expect(faceNamed(editor, /^Host(,|$)/)).toBeVisible();
      await expectPageAxeClean(editor);
    });
  });

  test("every screen shows the same names, and a reload keeps its number", async ({
    browser,
  }) => {
    test.setTimeout(150_000);
    await withRoleGuests(browser, async ({ host, editor, commenter }) => {
      await expect
        .poll(async () => (await faceLabels(editor)).length, {
          timeout: 15_000,
        })
        .toBe(3);
      await expect
        .poll(async () => (await faceLabels(commenter)).length, {
          timeout: 15_000,
        })
        .toBe(3);
      const hostSees = await personNames(host);
      expect(Object.values(hostSees).sort()).toEqual([
        "Guest",
        "Guest 2",
        "Guest 3",
      ]);
      const editorSees = await personNames(editor);
      const commenterSees = await personNames(commenter);
      for (const [id, name] of Object.entries(editorSees)) {
        if (id in hostSees) expect(hostSees[id]).toBe(name);
        if (id in commenterSees) expect(commenterSees[id]).toBe(name);
      }
      expect(Object.values(commenterSees).sort()).toEqual([
        "Guest",
        "Guest 3",
        "Host",
      ]);

      await commenter.reload();
      await expect
        .poll(async () => (await faceLabels(commenter)).length, {
          timeout: 20_000,
        })
        .toBe(3);
      await expect
        .poll(() => personNames(commenter), { timeout: 20_000 })
        .toEqual(commenterSees);
      await expect(faceNamed(host, /^Guest 2, Commenter/)).toBeVisible({
        timeout: 20_000,
      });
      await expect(faceNamed(editor, /^Guest 2, Commenter/)).toBeVisible({
        timeout: 20_000,
      });
      const hostAfter = await personNames(host);
      expect(Object.values(hostAfter).sort()).toEqual(
        Object.values(hostSees).sort(),
      );
      for (const [id, name] of Object.entries(hostAfter)) {
        if (id in hostSees) expect(hostSees[id]).toBe(name);
      }
    });
  });

  test("stopping the Viewer link takes its person out of the host's people", async ({
    browser,
  }) => {
    test.setTimeout(150_000);
    await withRoleGuests(
      browser,
      async ({ host, viewer, projectPath, tokens }) => {
        await revokeLink(host, tokens.viewer, projectPath);
        const gone = faceNamed(host, /^Guest 3, Viewer/);
        const toggle = viewer.locator(".sys-play-btn").first();
        await expect(toggle).toBeVisible({ timeout: 15_000 });
        await expect(async () => {
          if (!(await viewer.getByText(DEAD_TITLE).isVisible())) {
            await toggle.click({ timeout: 2_000, force: true });
          }
          await expect(gone).toHaveCount(0, { timeout: 1_500 });
        }).toPass({ timeout: REVOKE_TIMEOUT_MS, intervals: [1_000] });
        await expect(viewer.getByText(DEAD_TITLE)).toBeVisible({
          timeout: 15_000,
        });
        await expect(faceNamed(host, /^Guest 2, Commenter/)).toBeVisible();
      },
    );
  });
});

test.describe("people show link roles on a phone", () => {
  test("the project menu card names the role and the page does not scroll sideways", async ({
    browser,
  }) => {
    test.setTimeout(120_000);
    await withShareableProject(async (projectPath) =>
      withBrowserPages(
        browser,
        [{ viewport: PHONE }, { viewport: DESKTOP }],
        async ([host, guest]) => {
          await openHostShare(host as Page, projectPath);
          const token = await createReviewShare(
            host as Page,
            projectPath,
            "commenter",
          );
          await (guest as Page).addInitScript(
            ([key, name]) =>
              localStorage.setItem(key as string, name as string),
            [GUEST_NAME_KEY, LONG_NAME],
          );
          await openGuestShare(guest as Page, token);
          const page = host as Page;
          const named = new RegExp(`^${LONG_NAME}(,|$)`);
          if (await rightFolded(page)) {
            const menu = await openProjectMenu(page);
            const card = menu.locator(".avatar-card[role=group]").first();
            await expect(card).toBeVisible({ timeout: 15_000 });
            await expect(card).toContainText(LONG_NAME);
            await expect(card).toContainText("Commenter");
            await expect(card).toHaveAttribute("aria-label", named);
            await expectCardFits(card, PHONE.width);
            await page.keyboard.press("Escape");
          } else {
            const menu = await openPeopleMenu(page, faceNamed(page, named));
            await expect(menu).toContainText(LONG_NAME);
            await expect(menu).toContainText("Commenter");
            const card = menu.locator(".avatar-card[role=group]").first();
            await expect(card).toHaveAttribute("aria-label", named);
            await expectCardFits(card, PHONE.width);
            await page.keyboard.press("Escape");
          }
        },
      ),
    );
  });
});

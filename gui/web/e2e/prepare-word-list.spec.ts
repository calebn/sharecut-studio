import fs from "node:fs";
import path from "node:path";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { withSharedProject } from "./guestLink";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject } from "./shareableProject";
import { openGuestShare } from "./shareNavigation";
import { goToStage, openProject, phone } from "./stageNav";
import { openScript } from "./transcriptEdit";

const LAYOUTS = [
  { name: "1280x800 mouse", width: 1280, height: 800, touch: false },
  { name: "390x844 touch", width: 390, height: 844, touch: true },
  { name: "320x568 touch", width: 320, height: 568, touch: true },
];

const PROOF_DIR = process.env.UI_PROOF_DIR;
const GLOSSARY = "/api/transcript/glossary";
const FIRST_PAIR: [string, string] = ["wazoo", "Wazzu"];
const MORE_PAIRS: [string, string][] = [
  ["zorble", "Zorbyl"],
  ["quindle", "Quindel"],
  ["frumbo", "Frumbeau"],
  ["tessik", "Tessique"],
  ["plonder", "Plondre"],
  ["vexlar", "Vexler"],
  ["mirbo", "Mirbeau"],
];
const UNDO = "Undo remove from word list";
const UNDO_APPLY = "Undo apply word list";

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = createRelocatedE2eProject("sharecut-e2e-prepare-words-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

async function seed(page: Page, pairs: [string, string][]) {
  for (const [heard, corrected] of pairs) {
    const response = await page.request.post(GLOSSARY, {
      data: { path: projectPath, heard, corrected },
    });
    expect(response.ok(), await response.text()).toBe(true);
  }
}

async function words(page: Page) {
  const response = await page.request.get(
    `${GLOSSARY}?path=${encodeURIComponent(projectPath)}`,
  );
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()).entries as {
    match: string;
    replace: string;
  }[];
}

const group = (page: Page) => page.getByRole("group", { name: "Word list" });
const rows = (page: Page) => group(page).getByRole("listitem");
const removeButton = (page: Page, heard: string, corrected: string) =>
  group(page).getByRole("button", {
    name: `Remove “${heard} → ${corrected}” from the word list`,
    exact: true,
  });
const applyButton = (page: Page) =>
  group(page).getByRole("button", { name: "Apply to transcript", exact: true });
const toast = (page: Page) => page.locator(".ui-toast-region--app .ui-toast");

async function press(target: Locator, touch: boolean) {
  if (touch) await target.tap();
  else await target.click();
}

async function openPrepare(page: Page) {
  await openProject(page, projectPath, { stage: "prepare" });
  await expect(page.getByRole("main", { name: "Prepare" })).toBeVisible();
}

async function expectNoAsideOverflow(page: Page) {
  const overflow = await group(page).evaluate((el) => {
    const aside = el.closest(".sys-prepare-aside") ?? el;
    return aside.scrollWidth - aside.clientWidth;
  });
  expect(overflow).toBeLessThanOrEqual(0);
  await expect
    .poll(() =>
      page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
      ),
    )
    .toBeLessThanOrEqual(0);
}

async function expectTouchTarget(target: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  expect(box?.width).toBeGreaterThanOrEqual(44);
  expect(box?.height).toBeGreaterThanOrEqual(44);
}

async function expectNoOverlap(page: Page) {
  const boxes = await group(page)
    .locator(".sys-wordlist-row")
    .evaluateAll((items) =>
      items.map((item) => {
        const rect = (selector: string) => {
          const r = item.querySelector(selector)!.getBoundingClientRect();
          return { x: r.left, y: r.top, w: r.width, h: r.height };
        };
        return {
          remove: rect(".sys-wordlist-remove"),
          text: rect(".sys-wordlist-text"),
        };
      }),
    );
  const meets = (
    a: { x: number; y: number; w: number; h: number },
    b: { x: number; y: number; w: number; h: number },
  ) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  expect(boxes.length).toBeGreaterThanOrEqual(3);
  boxes.forEach((one, at) => {
    expect(meets(one.remove, one.text)).toBe(false);
    const next = boxes[at + 1];
    if (next) expect(meets(one.remove, next.remove)).toBe(false);
  });
}

async function proof(page: Page, name: string) {
  if (!PROOF_DIR) return;
  fs.mkdirSync(PROOF_DIR, { recursive: true });
  await group(page).scrollIntoViewIfNeeded();
  await page.screenshot({ path: path.join(PROOF_DIR, `${name}.png`) });
}

const searchBox = (page: Page) =>
  group(page).getByRole("searchbox", { name: "Search the word list" });
const sortSelect = (page: Page) =>
  group(page).getByRole("combobox", { name: "Sort" });

async function expectFieldSize(target: Locator) {
  await target.scrollIntoViewIfNeeded();
  const box = await target.boundingBox();
  expect(box?.height).toBeGreaterThanOrEqual(44);
  const size = await target.evaluate((el) =>
    Number.parseFloat(getComputedStyle(el).fontSize),
  );
  expect(size).toBeGreaterThanOrEqual(16);
}

for (const { name, width, height, touch } of LAYOUTS) {
  test.describe(`Prepare word list at ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: touch });

    test("search and sort narrow the rows, keep focus honest and stay axe clean", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, ...MORE_PAIRS]);
      await openPrepare(page);
      await expect(searchBox(page)).toBeVisible();
      await expect(sortSelect(page)).toBeVisible();
      if (touch) {
        await expectFieldSize(searchBox(page));
        await expectFieldSize(sortSelect(page));
      }

      await searchBox(page).fill("zor");
      await expect(rows(page)).toHaveCount(1);
      await expect(rows(page).first()).toContainText("Zorbyl");
      await expect(
        group(page).getByRole("button", { name: /^Show / }),
      ).toHaveCount(0);
      await expect(group(page).getByRole("status")).toHaveText("1 of 8 words");
      await expectPageAxeClean(page);
      if (width === 320) await expectNoAsideOverflow(page);

      await searchBox(page).fill("nothing");
      await expect(group(page).getByRole("status")).toHaveText(
        "No words match “nothing”.",
      );
      const clear = group(page).getByRole("button", { name: "Clear search" });
      if (touch) await expectTouchTarget(clear);
      await press(clear, touch);
      await expect(searchBox(page)).toBeFocused();
      await expect(searchBox(page)).toHaveValue("");
      await expect(rows(page)).toHaveCount(5);

      await searchBox(page).fill("zor");
      await expect(rows(page)).toHaveCount(1);
      await press(removeButton(page, ...MORE_PAIRS[0]!), touch);
      await expect(rows(page)).toHaveCount(0);
      await expect(searchBox(page)).toBeFocused();
      await press(
        toast(page).getByRole("button", { name: UNDO, exact: true }),
        touch,
      );
      await expect(rows(page)).toHaveCount(1);
      await expect
        .poll(() => page.evaluate(() => document.activeElement?.tagName))
        .not.toBe("BODY");

      await searchBox(page).fill("");
      await sortSelect(page).selectOption("az");
      await expect(rows(page).first()).toContainText("Frumbeau");
      const undoRemove = toast(page).getByRole("button", {
        name: UNDO,
        exact: true,
      });
      await expect(async () => {
        await press(removeButton(page, "frumbo", "Frumbeau"), touch);
        await expect(undoRemove).toBeVisible({ timeout: 1000 });
      }).toPass();
      await press(undoRemove, touch);
      await expect(rows(page).first()).toContainText("Frumbeau");
      await expect
        .poll(() => page.evaluate(() => document.activeElement?.tagName))
        .not.toBe("BODY");
      await expectPageAxeClean(page);
    });

    test("loads this episode's words from the server, newest first, under Help the transcriber", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, MORE_PAIRS[0]!]);
      await openPrepare(page);
      const help = page.getByRole("region", { name: "Help the transcriber" });
      await expect(
        help.getByRole("heading", { level: 3, name: "Word list" }),
      ).toBeVisible();
      await expect(rows(page)).toHaveCount(2);
      await expect(rows(page).first()).toContainText("zorble");
      await expect(rows(page).first()).toContainText("Zorbyl");
      await expect(rows(page).last()).toContainText("wazoo");
      await expect(
        group(page).getByText(
          "Applied the next time the transcript is cleaned up, or now with Apply to transcript.",
          { exact: false },
        ),
      ).toBeVisible();
      await expectPageAxeClean(page);
      await expectNoAsideOverflow(page);
      await proof(page, `list-rows-${width}x${height}`);
    });

    test("Remove targets and word text never overlap", async ({ page }) => {
      test.skip(!touch, "the 44 px targets apply to a coarse pointer");
      await seed(page, [FIRST_PAIR, ...MORE_PAIRS.slice(0, 3)]);
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(4);
      await expectNoOverlap(page);
    });

    test("Remove drops the row at once, focus moves on, and Undo brings it back first", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, MORE_PAIRS[0]!, MORE_PAIRS[1]!]);
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(3);
      const [heard, corrected] = MORE_PAIRS[0]!;

      await press(removeButton(page, heard, corrected), touch);
      await expect(toast(page)).toContainText(
        "Removed “Zorbyl” from the word list",
      );
      await expect(rows(page)).toHaveCount(2);
      await expect(rows(page).filter({ hasText: heard })).toHaveCount(0);
      await expect(removeButton(page, ...FIRST_PAIR)).toBeFocused();
      expect(await words(page)).toHaveLength(2);

      await press(
        toast(page).getByRole("button", { name: UNDO, exact: true }),
        touch,
      );
      await expect(toast(page)).toContainText("Added “Zorbyl” back");
      await expect(rows(page)).toHaveCount(3);
      await expect(rows(page).first()).toContainText(heard);
      await expect(removeButton(page, heard, corrected)).toBeFocused();
      expect(await words(page)).toHaveLength(3);
    });

    test("removing the last row hands focus to the title", async ({ page }) => {
      await seed(page, [FIRST_PAIR]);
      await openPrepare(page);
      await press(removeButton(page, ...FIRST_PAIR), touch);
      await expect(rows(page)).toHaveCount(0);
      await expect(
        group(page).getByText(/^No words yet\. When you fix a misheard word/),
      ).toBeVisible();
      await expect(
        group(page).getByRole("heading", { name: "Word list" }),
      ).toBeFocused();
      await expectPageAxeClean(page);
    });

    test("shows five and Show all N words from seven rows", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, ...MORE_PAIRS]);
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(5);
      const more = group(page).getByRole("button", {
        name: "Show all 8 words",
      });
      await expect(more).toHaveAttribute("aria-expanded", "false");
      if (touch) await expectTouchTarget(more);
      await proof(page, `list-many-${width}x${height}`);
      await press(more, touch);
      await expect(rows(page)).toHaveCount(8);
      const fewer = group(page).getByRole("button", {
        name: "Show fewer words",
      });
      await expect(fewer).toHaveAttribute("aria-expanded", "true");
      await expect(fewer).toBeFocused();
      await expectPageAxeClean(page);
      await press(fewer, touch);
      await expect(rows(page)).toHaveCount(5);
    });

    test("six rows show in full with no toggle", async ({ page }) => {
      await seed(page, [FIRST_PAIR, ...MORE_PAIRS.slice(0, 5)]);
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(6);
      await expect(
        group(page).getByRole("button", { name: /^Show / }),
      ).toHaveCount(0);
    });

    test("a row the cleanup cannot use says so and stays removable", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, MORE_PAIRS[0]!]);
      await page.route(
        (url) => url.pathname === GLOSSARY,
        async (route) => {
          if (route.request().method() !== "GET") return route.fallback();
          const response = await route.fetch();
          const body = await response.json();
          for (const entry of body.entries)
            if (entry.match === "wazoo") entry.active = false;
          return route.fulfill({ response, json: body });
        },
      );
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(2);
      const inactive = rows(page).filter({ hasText: "wazoo" });
      await expect(inactive).toContainText(
        "Not used. Another spelling for these words takes priority.",
      );
      await expect(rows(page).filter({ hasText: "zorble" })).not.toContainText(
        "Not used",
      );
      await expect(removeButton(page, ...FIRST_PAIR)).toBeEnabled();
      await expectPageAxeClean(page);
    });

    test("a failed load says so and Try again loads the list", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR]);
      let failing = true;
      await page.route(
        (url) => url.pathname === GLOSSARY,
        (route) => {
          if (failing && route.request().method() === "GET")
            return route.fulfill({
              status: 500,
              contentType: "application/json",
              body: JSON.stringify({ detail: "boom" }),
            });
          return route.fallback();
        },
      );
      await openPrepare(page);
      await expect(
        group(page).getByText("Couldn't load the word list."),
      ).toBeVisible();
      await expect(group(page)).not.toContainText("boom");
      const retry = group(page).getByRole("button", {
        name: "Try again to load the word list",
      });
      if (touch) await expectTouchTarget(retry);
      await expectPageAxeClean(page);
      failing = false;
      await press(retry, touch);
      await expect(rows(page)).toHaveCount(1);
      await expect(group(page).getByText("Couldn't load")).toHaveCount(0);
    });

    test("a word added from the offer toast shows in Prepare without a reload", async ({
      page,
    }) => {
      await openProject(page, projectPath);
      if (touch && width < 500) await phone.showText(page);
      const script = await openScript(page);
      const word = script.locator(
        '.sys-script-word[data-word-key="reference::3"]',
      );
      await press(word, touch);
      await word.press("F2");
      const field = script.getByRole("textbox", { name: /^Fix text/ });
      await field.fill("Wazzu");
      await field.press("Enter");
      const add = toast(page).getByRole("button", {
        name: "Add to word list",
        exact: true,
      });
      await expect(add).toBeVisible();
      await press(add, touch);
      await expect(toast(page)).toContainText("Added “Wazzu”");
      const added = (await words(page))[0]!;
      await goToStage(page, "prepare");
      await expect(rows(page)).toHaveCount(1);
      await expect(rows(page).first()).toContainText(added.replace);
    });

    async function seedApplicableWord(page: Page) {
      await openProject(page, projectPath);
      if (touch && width < 500) await phone.showText(page);
      const script = await openScript(page);
      const original = (
        await script
          .locator('.sys-script-word[data-word-key="reference::3"]')
          .innerText()
      ).trim();
      await seed(page, [[original, "Wazzu"]]);
      await goToStage(page, "prepare");
      await expect(rows(page)).toHaveCount(1);
      return original;
    }

    async function scriptWord(page: Page) {
      await goToStage(page, "edit");
      const script = await openScript(page);
      return script.locator('.sys-script-word[data-word-key="reference::3"]');
    }

    test("the toast Undo right after Apply to transcript restores the word", async ({
      page,
    }) => {
      const original = await seedApplicableWord(page);
      await expectPageAxeClean(page);
      const apply = applyButton(page);
      if (touch) await expectTouchTarget(apply);
      await proof(page, `apply-button-${width}x${height}`);
      await press(apply, touch);
      await expect(toast(page)).toContainText("Applied the word list in");
      await expect(apply).toBeFocused();
      await expect(apply).not.toHaveAttribute("aria-busy", "true");
      await press(
        toast(page).getByRole("button", { name: UNDO_APPLY, exact: true }),
        touch,
      );
      await expect(await scriptWord(page)).toContainText(original);
    });

    test("Apply to transcript fixes the word in the Script and History undoes the step it names", async ({
      page,
    }) => {
      const original = await seedApplicableWord(page);
      await press(applyButton(page), touch);
      await expect(toast(page)).toContainText("Applied the word list in");
      await expect(await scriptWord(page)).toContainText("Wazzu");
      const undo = page.locator('button[aria-label="Undo"]:visible').first();
      await expect(undo).toHaveAttribute(
        "title",
        /^Undo Applied the word list/,
      );
      await press(undo, touch);
      await expect(await scriptWord(page)).toContainText(original);
    });

    test("Apply to transcript shows on a long list without opening Show all", async ({
      page,
    }) => {
      await seed(page, [FIRST_PAIR, ...MORE_PAIRS]);
      await openPrepare(page);
      await expect(rows(page)).toHaveCount(5);
      const apply = applyButton(page);
      await expect(apply).toBeVisible();
      if (touch) await expectTouchTarget(apply);
      await proof(page, `apply-long-list-${width}x${height}`);
    });
  });
}

test.describe("Prepare word list at 1280x800 with a mouse", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("rows sit in the right column and the page is axe clean", async ({
    page,
  }) => {
    await seed(page, [FIRST_PAIR, ...MORE_PAIRS.slice(0, 2)]);
    await openPrepare(page);
    await expect(rows(page)).toHaveCount(3);
    const box = (await group(page).boundingBox())!;
    expect(box.x).toBeGreaterThan(900);
    expect(box.width).toBeLessThanOrEqual(340);
    const target = (await removeButton(page, ...FIRST_PAIR).boundingBox())!;
    expect(target.width).toBeGreaterThanOrEqual(24);
    expect(target.height).toBeGreaterThanOrEqual(24);
    await expectPageAxeClean(page);
  });

  test("a window focus after another window added a word shows it", async ({
    page,
  }) => {
    await seed(page, [FIRST_PAIR]);
    await openPrepare(page);
    await expect(rows(page)).toHaveCount(1);
    await seed(page, [MORE_PAIRS[0]!]);
    await expect(async () => {
      await page.evaluate(() => window.dispatchEvent(new Event("focus")));
      await expect(rows(page)).toHaveCount(2, { timeout: 1000 });
    }).toPass({ timeout: 20_000 });
    await expect(rows(page).first()).toContainText("zorble");
  });

  test("Remove and Undo work from the keyboard and F8 returns focus to where it was", async ({
    page,
  }) => {
    await seed(page, [FIRST_PAIR, MORE_PAIRS[0]!]);
    await openPrepare(page);
    const [heard, corrected] = MORE_PAIRS[0]!;
    await removeButton(page, heard, corrected).focus();
    await page.keyboard.press("Enter");
    await expect(rows(page)).toHaveCount(1);
    await expect(removeButton(page, ...FIRST_PAIR)).toBeFocused();
    await expect(toast(page)).toContainText("Removed “Zorbyl”");
    await page.keyboard.press("F8");
    await expect(
      toast(page).getByRole("button", { name: UNDO, exact: true }),
    ).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(rows(page).first()).toContainText(heard);
    await expect(removeButton(page, ...FIRST_PAIR)).toBeFocused();
  });

  test("a guest never sees the word list and sends no request for it", async ({
    browser,
  }) => {
    await withSharedProject(
      browser,
      [{ viewport: { width: 1280, height: 800 } }],
      ["editor"],
      async ([, guest], links) => {
        let glossary = 0;
        guest!.on("request", (request) => {
          if (request.url().includes(GLOSSARY)) glossary += 1;
        });
        await openGuestShare(guest!, links.editor!);
        await expect(guest!.getByRole("tab", { name: /^Prepare/ })).toHaveCount(
          0,
        );
        await expect(group(guest!)).toHaveCount(0);
        expect(glossary).toBe(0);
      },
    );
  });
});

for (const { name, width, height } of LAYOUTS.slice(1)) {
  test.describe(`Prepare word list at 200% text and ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: true });

    test("long and short words wrap, targets stay 44 px and nothing overflows", async ({
      page,
    }) => {
      const long = "extraordinarily".repeat(6);
      const heard = `q${long}`;
      await seed(page, [
        FIRST_PAIR,
        ...MORE_PAIRS,
        [heard, long.toUpperCase()],
      ]);
      await openPrepare(page);
      await setRootFontSize(page, 32);
      await expect(rows(page)).toHaveCount(5);
      await expect(
        rows(page).filter({ hasText: long.toUpperCase() }),
      ).toHaveCount(1);
      await expectNoAsideOverflow(page);
      const buttons = group(page).getByRole("button");
      for (const button of await buttons.all()) await expectTouchTarget(button);
      await group(page)
        .getByRole("button", { name: /^Show all/ })
        .tap();
      await expect(rows(page)).toHaveCount(9);
      await expectNoOverlap(page);
      await expectNoAsideOverflow(page);
      for (const button of await group(page).getByRole("button").all())
        await expectTouchTarget(button);
      await expectPageAxeClean(page);
      await proof(page, `list-${width}x${height}-200pct`);
    });
  });
}

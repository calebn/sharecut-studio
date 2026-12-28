import fs from "node:fs";
import path from "node:path";
import {
  expect,
  type Locator,
  type Page,
  type Request,
  test,
} from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { e2eProjectPath } from "./env";
import { withSharedProject } from "./guestLink";
import {
  createRelocatedE2eProject,
  removeRelocatedE2eProject,
} from "./liveProject";
import { setWordConfidence, setWordText } from "./projectWords";
import { setRootFontSize } from "./rootFontSize";
import { switchE2eProject, withShareableProject } from "./shareableProject";
import { openGuestShare } from "./shareNavigation";
import { openHistorySheet, openPanel, openProject, phone } from "./stageNav";
import { openScript, selectWord } from "./transcriptEdit";

const LAYOUTS = [
  { name: "1280x800 mouse", width: 1280, height: 800, touch: false },
  { name: "390x844 touch", width: 390, height: 844, touch: true },
  { name: "320x568 touch", width: 320, height: 568, touch: true },
];

const PROOF_DIR = process.env.UI_PROOF_DIR;
const SUGGEST = "/api/transcript/glossary/suggest";
const GLOSSARY = "/api/transcript/glossary";
const ADD = "Add to word list";
const REMOVE = "Remove from word list";
const FIRST = "reference::3";
const SECOND = "reference::24";
const COMMON = "reference::17";

function wazooProject(prefix: string, unsure = false) {
  const copy = createRelocatedE2eProject(prefix);
  const data = JSON.parse(fs.readFileSync(copy.projectPath, "utf8"));
  setWordText(data, copy.workspaceDir, "reference", [3, 24], "wazoo");
  if (unsure) {
    data.editorial.edit_decisions = [];
    data.editorial.edit_log = [];
    if (data.review) data.review.comments = [];
    setWordConfidence(data, copy.workspaceDir, "reference", [3], 0.4);
    fs.rmSync(
      path.join(
        copy.workspaceDir,
        "artifacts",
        "transcript_refine_status.json",
      ),
      { force: true },
    );
  }
  fs.writeFileSync(copy.projectPath, `${JSON.stringify(data, null, 2)}\n`);
  return copy;
}

let projectPath: string;
let workspaceDir: string;

test.beforeEach(async () => {
  const fixture = wazooProject("sharecut-e2e-word-list-");
  projectPath = fixture.projectPath;
  workspaceDir = fixture.workspaceDir;
  await switchE2eProject(projectPath);
});

test.afterEach(async () => {
  await switchE2eProject(e2eProjectPath);
  if (workspaceDir) removeRelocatedE2eProject(workspaceDir);
});

type Wire = { suggests: number; glossary: number; timings: string[] };

function watchWire(page: Page): Wire {
  const wire: Wire = { suggests: 0, glossary: 0, timings: [] };
  const started = new Map<Request, number>();
  page.on("request", (request) => {
    started.set(request, Date.now());
    if (request.url().includes(SUGGEST)) wire.suggests += 1;
    if (request.url().includes(GLOSSARY)) wire.glossary += 1;
  });
  page.on("response", (response) => {
    const request = response.request();
    const begin = started.get(request);
    if (begin === undefined) return;
    const isFix =
      request.method() === "POST" &&
      request.postDataJSON()?.type === "CorrectTranscriptWord";
    if (!request.url().includes(SUGGEST) && !isFix) return;
    const label = isFix ? "fix" : "suggest";
    wire.timings.push(`${label}@${begin}+${Date.now() - begin}ms`);
  });
  return wire;
}

function logTimings(wire: Wire, shownAt: number, layout: string) {
  const text = `[word-list-offer ${layout}] ${wire.timings.join(" ")} toast@${shownAt}`;
  test.info().annotations.push({ type: "suggest-wait", description: text });
}

const toast = (page: Page) => page.locator(".ui-toast-region--app .ui-toast");
const toastButton = (page: Page, name: string) =>
  toast(page).getByRole("button", { name, exact: true });

async function press(target: Locator, touch: boolean) {
  if (touch) await target.tap();
  else await target.click();
}

async function openFix(page: Page, touch: boolean) {
  await openProject(page, projectPath);
  if (touch && page.viewportSize()!.width < 500) await phone.showText(page);
  return openScript(page);
}

async function fixWord(
  script: Locator,
  key: string,
  text: string,
  touch: boolean,
) {
  const word = script.locator(`.sys-script-word[data-word-key="${key}"]`);
  await press(word, touch);
  await word.press("F2");
  const field = script.getByRole("textbox", { name: /^Fix text/ });
  await expect(field).toBeFocused();
  await field.fill(text);
  await field.press("Enter");
  await expect(field).toHaveCount(0);
  return word;
}

async function list(page: Page) {
  const response = await page.request.get(
    `${GLOSSARY}?path=${encodeURIComponent(projectPath)}`,
  );
  expect(response.ok(), await response.text()).toBe(true);
  return (await response.json()).entries as {
    match: string;
    replace: string;
  }[];
}

async function expectTouchTargets(page: Page, names: string[], touch: boolean) {
  for (const name of names) {
    const button = toastButton(page, name);
    await expect(button).toBeInViewport({ ratio: 1 });
    if (!touch) continue;
    const box = await button.boundingBox();
    expect(box?.width, name).toBeGreaterThanOrEqual(44);
    expect(box?.height, name).toBeGreaterThanOrEqual(44);
  }
}

async function expectNoFocusInToast(page: Page) {
  expect(
    await page.evaluate(
      () => document.activeElement?.closest(".ui-toast") ?? null,
    ),
  ).toBeNull();
}

async function proof(page: Page, name: string) {
  if (!PROOF_DIR || name.endsWith("320x568")) return;
  fs.mkdirSync(PROOF_DIR, { recursive: true });
  await page.screenshot({ path: path.join(PROOF_DIR, `${name}.png`) });
}

async function redoViaHistory(page: Page, touch: boolean) {
  const redo = page.getByRole("button", { name: "Redo", exact: true }).first();
  if (touch) await redo.tap();
  else await redo.click();
}

async function undoViaHistory(page: Page, touch: boolean) {
  if (!touch) {
    await page.keyboard.press("ControlOrMeta+Z");
    return;
  }
  await page.getByRole("button", { name: "Undo", exact: true }).first().tap();
}

for (const { name, width, height, touch } of LAYOUTS) {
  test.describe(`Add to word list at ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: touch });

    test("a fix offers Add, Add posts the Added toast, and its Undo removes the word", async ({
      page,
    }) => {
      const wire = watchWire(page);
      const script = await openFix(page, touch);
      const fixed = page.waitForResponse(
        (r) =>
          r.request().postDataJSON()?.type === "CorrectTranscriptWord" &&
          r.request().method() === "POST",
      );
      const word = await fixWord(script, FIRST, "Wazzu", touch);
      await fixed;
      await expect(toast(page)).toContainText("Text fixed: Wazzu");
      const shownAt = Date.now();
      await expect(toastButton(page, ADD)).toBeVisible();
      await expect(toastButton(page, "Undo")).toBeVisible();
      await expect(toastButton(page, "Dismiss")).toBeVisible();
      await expectTouchTargets(page, [ADD, "Undo", "Dismiss"], touch);
      await expect(word).toBeFocused();
      await expectNoFocusInToast(page);
      await expectPageAxeClean(page);
      logTimings(wire, shownAt, name);
      await proof(page, `offer-${width}x${height}`);

      await press(toastButton(page, ADD), touch);
      await expect(toast(page)).toContainText(
        "Added “Wazzu” to this episode's word list",
      );
      await proof(page, `added-${width}x${height}`);
      expect(await list(page)).toEqual([
        expect.objectContaining({ match: "wazoo", replace: "Wazzu" }),
      ]);
      await expectTouchTargets(page, ["Undo add to word list"], touch);

      await press(toastButton(page, "Undo add to word list"), touch);
      await expect(toast(page)).toContainText(
        "Removed “Wazzu” from the word list",
      );
      expect(await list(page)).toEqual([]);
      await expect(script.getByRole("button", { name: /^Wazzu/ })).toHaveCount(
        1,
      );
    });

    test("undoing the fix after Add offers Remove from word list, and its Undo adds it back", async ({
      page,
    }) => {
      const script = await openFix(page, touch);
      await fixWord(script, FIRST, "Wazzu", touch);
      await press(toastButton(page, ADD), touch);
      await expect(toast(page)).toContainText("Added “Wazzu”");

      await undoViaHistory(page, touch);
      await expect(toast(page)).toContainText(
        "Undid the fix. “Wazzu” stays in the word list",
      );
      await expectTouchTargets(page, [REMOVE, "Dismiss"], touch);
      expect(await list(page)).toHaveLength(1);

      await redoViaHistory(page, touch);
      await expect(toast(page)).toHaveCount(0);
      await undoViaHistory(page, touch);
      await expect(toast(page)).toContainText(
        "Undid the fix. “Wazzu” stays in the word list",
      );

      await press(toastButton(page, REMOVE), touch);
      await expect(toast(page)).toContainText(
        "Removed “Wazzu” from the word list",
      );
      expect(await list(page)).toEqual([]);

      await press(toastButton(page, "Undo remove from word list"), touch);
      await expect(toast(page)).toContainText(
        "Added “Wazzu” back to the word list",
      );
      expect(await list(page)).toHaveLength(1);
    });

    test("Dismiss declines and the same pair is not offered or asked about again", async ({
      page,
    }) => {
      const wire = watchWire(page);
      const script = await openFix(page, touch);
      await fixWord(script, FIRST, "Wazzu", touch);
      await expect(toastButton(page, ADD)).toBeVisible();
      await press(toastButton(page, "Dismiss"), touch);
      await expect(toast(page)).toHaveCount(0);
      expect(wire.suggests).toBe(1);

      await fixWord(script, SECOND, "Wazzu", touch);
      await expect(toast(page)).toContainText("Text fixed: Wazzu");
      await expect(toastButton(page, "Undo")).toBeVisible();
      await expect(toastButton(page, ADD)).toHaveCount(0);
      expect(wire.suggests).toBe(1);
      expect(await list(page)).toEqual([]);
    });

    test("a common word is fixed with no offer after one suggest request", async ({
      page,
    }) => {
      const wire = watchWire(page);
      const script = await openFix(page, touch);
      await fixWord(script, COMMON, "they", touch);
      await expect(toast(page)).toContainText("Text fixed: they");
      await expect(toastButton(page, ADD)).toHaveCount(0);
      await expect.poll(() => wire.suggests).toBe(1);
    });
  });
}

test.describe("Add to word list after Go back in History", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("the Remove offer is pressable over the History dialog", async ({
    page,
  }) => {
    const script = await openFix(page, false);
    await fixWord(script, FIRST, "Wazzu", false);
    await toastButton(page, ADD).click();
    await expect(toast(page)).toContainText("Added “Wazzu”");

    const history = await openHistorySheet(page);
    await history.locator(".history-list .history-row").first().click();
    await history.getByRole("button", { name: "Go back to this" }).click();
    await expect(toast(page)).toContainText("stays in the word list");

    await toastButton(page, REMOVE).click({ timeout: 5_000 });
    await expect(toast(page)).toContainText(
      "Removed “Wazzu” from the word list",
    );
    await expect(history).toBeVisible();
    expect(await list(page)).toEqual([]);
  });
});

test.describe("Add to word list with a keyboard", () => {
  test.use({ viewport: { width: 1280, height: 800 } });

  test("F8 reaches Add, Enter adds, Esc dismisses and focus returns", async ({
    page,
  }) => {
    const script = await openFix(page, false);
    const word = await fixWord(script, FIRST, "Wazzu", false);
    await expect(toastButton(page, ADD)).toBeVisible();
    await expect(word).toBeFocused();

    await page.keyboard.press("F8");
    await expect(toastButton(page, ADD)).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(toast(page)).toContainText("Added “Wazzu”");
    await expect(word).toBeFocused();
    await page.keyboard.press("F8");
    await expect(toastButton(page, "Undo add to word list")).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(toast(page)).toContainText("Removed “Wazzu”");
    await expect(word).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(toast(page)).toHaveCount(0);

    const second = await fixWord(script, SECOND, "Wazzu", false);
    await expect(toast(page)).toContainText("Text fixed: Wazzu");
    await page.keyboard.press("F8");
    await expect(toastButton(page, "Undo")).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(toast(page)).toHaveCount(0);
    await expect(second).toBeFocused();
  });

  test("Esc on the offer declines it for good", async ({ page }) => {
    const wire = watchWire(page);
    const script = await openFix(page, false);
    await fixWord(script, FIRST, "Wazzu", false);
    await page.keyboard.press("F8");
    await expect(toastButton(page, ADD)).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(toast(page)).toHaveCount(0);

    await fixWord(script, SECOND, "Wazzu", false);
    await expect(toast(page)).toContainText("Text fixed: Wazzu");
    await expect(toastButton(page, ADD)).toHaveCount(0);
    expect(wire.suggests).toBe(1);
  });

  test("a fix pass with Tab offers on the next fix, and a displaced offer is offered again", async ({
    page,
  }) => {
    const wire = watchWire(page);
    const script = await openFix(page, false);
    const word = script.locator(`.sys-script-word[data-word-key="${FIRST}"]`);
    await word.click();
    await word.press("F2");
    const field = script.getByRole("textbox", { name: /^Fix text/ });
    await field.fill("Wazzu");
    await field.press("Tab");
    await expect(toast(page)).toContainText("Text fixed: Wazzu");
    await expect(toastButton(page, ADD)).toBeVisible();

    await fixWord(script, "reference::4", "fur", false);
    await expect(toast(page)).toContainText("Text fixed: fur");
    await expect(toastButton(page, ADD)).toHaveCount(0);

    await fixWord(script, SECOND, "Wazzu", false);
    await expect(toast(page)).toContainText("Text fixed: Wazzu");
    await expect(toastButton(page, ADD)).toBeVisible();
    expect(wire.suggests).toBeGreaterThanOrEqual(2);
  });
});

for (const { name, width, height, touch } of LAYOUTS.slice(0, 2)) {
  test.describe(`Review queue offer at ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: touch });

    async function openQueue(page: Page, path: string) {
      await openProject(page, path, { stage: "review" });
      await openPanel(page, "queue");
      await expect(page.locator(".rv-stage")).toBeVisible();
    }

    async function pickWazoo(page: Page) {
      const sheet = page.getByRole("dialog", { name: "Review queue" });
      if (touch) {
        await page.locator(".rv-phone-top").getByRole("button").first().tap();
        await expect(sheet).toBeVisible();
      }
      const rows = (touch ? sheet : page.locator(".rv-queue")).locator(
        ".sys-queue-main",
      );
      await expect(rows.filter({ hasText: "wazoo" })).toHaveCount(1);
      await rows.filter({ hasText: "wazoo" }).first().click();
      if (touch) await expect(sheet).toBeHidden();
    }

    test("fixing an unsure word offers Add", async ({ page }) => {
      await withShareableProject(
        async (reviewPath) => {
          const wire = watchWire(page);
          await openQueue(page, reviewPath);
          const stage = page.locator(".rv-stage");
          await pickWazoo(page);
          await press(stage.getByRole("button", { name: "Fix text" }), touch);
          await stage
            .getByRole("textbox", { name: /^Corrected text for/ })
            .fill("Wazzu");
          await press(stage.getByRole("button", { name: "Save" }), touch);
          await expect(toast(page)).toContainText("Fixed “wazoo” to “Wazzu”");
          await expect(toastButton(page, ADD)).toBeVisible();
          await expectTouchTargets(page, [ADD, "Undo", "Dismiss"], touch);
          await press(toastButton(page, ADD), touch);
          await expect(toast(page)).toContainText("Added “Wazzu”");
          const response = await page.request.get(
            `${GLOSSARY}?path=${encodeURIComponent(reviewPath)}`,
          );
          expect((await response.json()).entries).toHaveLength(1);
          expect(wire.suggests).toBe(1);
        },
        undefined,
        (prefix) => wazooProject(prefix, true),
      );
    });

    test("Looks right never asks about the word list", async ({ page }) => {
      await withShareableProject(
        async (reviewPath) => {
          const wire = watchWire(page);
          await openQueue(page, reviewPath);
          await pickWazoo(page);
          await press(
            page
              .locator(".rv-stage")
              .getByRole("button", { name: "Looks right" }),
            touch,
          );
          await expect(toast(page)).toContainText("Looks right");
          await expect(toastButton(page, ADD)).toHaveCount(0);
          expect(wire.suggests).toBe(0);
        },
        undefined,
        (prefix) => wazooProject(prefix, true),
      );
    });
  });
}

test("an Editor on a review link sees no offer and sends no word list request", async ({
  browser,
}) => {
  await withSharedProject(
    browser,
    [{ viewport: { width: 1280, height: 800 } }],
    ["editor"],
    async ([, guest], links) => {
      const wire = watchWire(guest!);
      await openGuestShare(guest!, links.editor!);
      const script = guest!.getByRole("region", { name: "Script" });
      const word = script.getByRole("button", { name: "uncle", exact: true });
      await selectWord(guest!, word.first());
      await guest!
        .getByRole("toolbar", { name: /^(Selection|Edit) actions$/ })
        .getByRole("button", { name: "Fix text" })
        .click();
      const field = script.getByRole("textbox", { name: "Fix text" });
      await field.fill("Wazzu");
      const fixed = guest!.waitForResponse(
        (r) =>
          r.request().method() === "POST" &&
          r.request().postDataJSON()?.type === "CorrectTranscriptWord",
      );
      await field.press("Enter");
      await fixed;
      await expect(toast(guest!)).toContainText("Text fixed: Wazzu");
      await expect(toastButton(guest!, ADD)).toHaveCount(0);
      await expect(toastButton(guest!, "Undo")).toBeVisible();
      const undone = guest!.waitForResponse(
        (r) =>
          r.request().method() === "POST" &&
          !r.url().includes(SUGGEST) &&
          !r.url().includes(GLOSSARY),
      );
      await toastButton(guest!, "Undo").click();
      await undone;
      expect(wire.suggests + wire.glossary).toBe(0);
    },
  );
});

for (const { name, width, height } of LAYOUTS.slice(1)) {
  test.describe(`Add to word list at 200% text and ${name}`, () => {
    test.use({ viewport: { width, height }, hasTouch: true });

    test("Add, Undo and Dismiss stay whole inside the toast", async ({
      page,
    }) => {
      const script = await openFix(page, true);
      await setRootFontSize(page, 32);
      await fixWord(script, FIRST, "Wazzu", true);
      await expect(toastButton(page, ADD)).toBeVisible();
      await expect(toastButton(page, "Undo")).toBeVisible();
      await expect(toastButton(page, "Dismiss")).toBeVisible();
      const card = toast(page);
      const box = (await card.boundingBox())!;
      const header = (await page.locator("header").first().boundingBox())!;
      for (const label of [ADD, "Undo", "Dismiss"]) {
        const target = (await toastButton(page, label).boundingBox())!;
        expect(target.height, label).toBeGreaterThanOrEqual(44);
        expect(target.y, label).toBeGreaterThanOrEqual(box.y - 1);
        expect(target.y + target.height, label).toBeLessThanOrEqual(
          box.y + box.height + 1,
        );
        expect(target.x, label).toBeGreaterThanOrEqual(box.x - 1);
        expect(target.x + target.width, label).toBeLessThanOrEqual(
          box.x + box.width + 1,
        );
        expect(target.y + target.height, label).toBeLessThanOrEqual(height);
        expect(target.x + target.width, label).toBeLessThanOrEqual(width);
        await expect(toastButton(page, label)).toBeInViewport({ ratio: 1 });
      }
      expect(
        await card.evaluate((el) => el.scrollHeight <= el.clientHeight + 1),
      ).toBe(true);
      expect(box.y).toBeGreaterThanOrEqual(header.y + header.height - 1);
      if (PROOF_DIR && width === 320) {
        fs.mkdirSync(PROOF_DIR, { recursive: true });
        await page.screenshot({
          path: path.join(PROOF_DIR, "offer-320x568-200pct.png"),
        });
      }
    });
  });
}

import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand, postHistoryMove } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { controlGeometry } from "./inspectorResponsiveEvidence";
import { expectNoHorizontalScroll } from "./modelsMock";
import { activeWordText } from "./projectWords";
import { setRootFontSize } from "./rootFontSize";
import { scriptScrollTo } from "./scriptBarFlow";
import { withShareableProject } from "./shareableProject";
import { openProject, phone } from "./stageNav";
import {
  longPressAt,
  openScript,
  selectWord,
  withDocumentCommandTypes,
} from "./transcriptEdit";

test.describe("Script Fix text", () => {
  test("F2 on a focused word opens Fix text and Escape gives the word back its focus", async ({
    page,
  }) => {
    await openProject(page, e2eProjectPath);
    const list = await openScript(page);
    const word = list.getByRole("button", { name: /^my(?: \(.*\))?$/ }).first();
    await word.focus();
    await page.keyboard.press("F2");
    const input = list.getByRole("textbox", { name: "Fix text" });
    await expect(input).toBeFocused();
    await expectPageAxeClean(page, ".sys-script");
    await input.press("Escape");
    await expect(input).toHaveCount(0);
    await expect(word).toBeFocused();
  });
  test("F2, type, Enter commits one undoable step; Mod+Z restores", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await expect(page.getByRole("heading", { level: 1 })).toContainText(
        /aligned dialogue/i,
      );
      const list = await openScript(page);
      const original = list
        .getByRole("button", { name: /^my(?: \(.*\))?$/ })
        .first();
      let committed = false;
      try {
        await withDocumentCommandTypes(page, async (commands) => {
          const input = list.getByRole("textbox", { name: "Fix text" });
          await original.dblclick();
          await expect(input).toHaveCount(0);
          await original.focus();
          await expect(original).toHaveAttribute("data-selected", "");
          await page.keyboard.type("qw");
          await expect(input).toHaveCount(0);
          await expect(original).toBeFocused();
          await expect(original).toHaveAttribute("data-selected", "");
          await page.keyboard.press("F2");
          await expect(input).toBeFocused();
          await input.press("Escape");
          await expect(input).toHaveCount(0);
          expect(commands).not.toContain("CorrectTranscriptWord");

          await original.focus();
          await page.keyboard.press("F2");
          await expect(input).toBeFocused();
          await expectPageAxeClean(page, ".sys-script");
          await input.fill("My");
          await input.press("Enter");
          await expect(
            list.getByRole("button", { name: /^My(?: \(.*\))?$/ }).first(),
          ).toBeVisible();
          committed = true;
          expect(commands).toContain("CorrectTranscriptWord");

          await page.keyboard.press("ControlOrMeta+Z");
          await expect(
            list.getByRole("button", { name: /^my(?: \(.*\))?$/ }).first(),
          ).toBeVisible();
          await expect(
            list.getByRole("button", { name: /^My(?: \(.*\))?$/ }),
          ).toHaveCount(0);
          committed = false;
        });
      } finally {
        if (committed) {
          await postHistoryMove(
            page,
            "e2e-inline-edit",
            "UndoHistory",
            projectPath,
          );
        }
      }
    });
  });
});

async function doubleTapFirstMy(page: Page) {
  const list = page.locator(".sys-script-body");
  const word = list.getByRole("button", { name: /^my(?: \(.*\))?$/ }).first();
  await word.scrollIntoViewIfNeeded();
  const point = await word.boundingBox();
  expect(point).not.toBeNull();
  const x = point!.x + point!.width / 2;
  const y = point!.y + point!.height / 2;
  await page.touchscreen.tap(x, y);
  await page.touchscreen.tap(x, y);
  const field = list.getByRole("textbox", { name: "Fix text" });
  await expect(field).toBeFocused();
  return { list, field };
}

test.describe("Phone Fix text", () => {
  test.use({
    viewport: { width: 320, height: 568 },
    hasTouch: true,
    reducedMotion: "reduce",
  });

  for (const cell of [
    { name: "small portrait", width: 320, height: 568 },
    { name: "portrait", width: 390, height: 844 },
    { name: "landscape", width: 844, height: 390 },
  ]) {
    test.describe(cell.name, () => {
      test.use({ viewport: { width: cell.width, height: cell.height } });

      test(`Fix text fits the ${cell.name} Script, uncovered and without overflow`, async ({
        page,
      }) => {
        await withShareableProject(async (projectPath) => {
          await openProject(page, projectPath);
          await phone.showText(page);
          const { field } = await doubleTapFirstMy(page);
          await field.fill("a considerably longer correction ".repeat(6));

          const fit = await page.evaluate(() => {
            const input = document.querySelector<HTMLElement>(
              ".sys-script-body [aria-label='Fix text']",
            )!;
            const body =
              document.querySelector<HTMLElement>(".sys-script-body")!;
            const box = input.getBoundingClientRect();
            const pane = body.getBoundingClientRect();
            const inset = 2;
            let covered = 0;
            for (const fy of [0, 0.5, 1]) {
              for (const fx of [0, 0.5, 1]) {
                const hit = document.elementFromPoint(
                  box.left + inset + fx * (box.width - 2 * inset),
                  box.top + inset + fy * (box.height - 2 * inset),
                );
                if (hit !== input && !input.contains(hit)) covered++;
              }
            }
            return {
              box,
              pane,
              scrollWidth: body.scrollWidth,
              clientWidth: body.clientWidth,
              width: window.innerWidth,
              height: window.innerHeight,
              covered,
            };
          });
          expect(fit.box.left).toBeGreaterThanOrEqual(fit.pane.left - 1);
          expect(fit.box.right).toBeLessThanOrEqual(fit.pane.right + 1);
          expect(fit.box.top).toBeGreaterThanOrEqual(fit.pane.top - 1);
          expect(fit.box.bottom).toBeLessThanOrEqual(fit.pane.bottom + 1);
          expect(fit.box.left).toBeGreaterThanOrEqual(-1);
          expect(fit.box.right).toBeLessThanOrEqual(fit.width + 1);
          expect(fit.box.top).toBeGreaterThanOrEqual(-1);
          expect(fit.box.bottom).toBeLessThanOrEqual(fit.height + 1);
          expect(fit.scrollWidth).toBeLessThanOrEqual(fit.clientWidth);
          expect(fit.covered).toBe(0);
          await expectNoHorizontalScroll(page);
          await expectPageAxeClean(page, ".sys-script");
          await field.press("Escape");
          await expect(field).toHaveCount(0);
        });
      });
    });
  }

  test("a double tap opens Fix text in the Script and a fix commits there", async ({
    page,
  }) => {
    await withShareableProject(async (projectPath) => {
      await openProject(page, projectPath);
      await phone.showText(page);
      const { list, field } = await doubleTapFirstMy(page);
      await expect(field).toBeInViewport({ ratio: 0.9 });
      await expectPageAxeClean(page, ".sys-script");

      let savedHead: string | null = null;
      let failed = false;
      let failure: unknown;
      try {
        await field.fill("My");
        const saving = page.waitForResponse(
          (response) =>
            response.request().method() === "POST" &&
            response.url().includes("/api/document/command") &&
            response.request().postDataJSON()?.type === "CorrectTranscriptWord",
        );
        await field.press("Enter");
        const reply = await saving;
        expect(reply.ok()).toBe(true);
        const result = (await reply.json()) as { history_head_id?: string };
        savedHead = result.history_head_id ?? null;
        expect(savedHead).not.toBeNull();
        await expect(
          list.getByRole("button", { name: /^My(?: \(.*\))?$/ }).first(),
        ).toBeVisible();
      } catch (error) {
        failed = true;
        failure = error;
      }
      if (savedHead) {
        try {
          await postDocumentCommand(
            page,
            "e2e-phone-correct-cleanup",
            "UndoHistory",
            {
              rerender: false,
              expected_head_id: savedHead,
            },
            projectPath,
          );
        } catch (error) {
          if (failed) {
            test.info().annotations.push({
              type: "Correction cleanup failure",
              description: String(error),
            });
          } else {
            failed = true;
            failure = error;
          }
        }
      }
      if (failed) throw failure;
    });
  });
});

for (const { name, viewport, touch, short } of [
  {
    name: "desktop",
    viewport: { width: 1280, height: 800 },
    touch: false,
    short: false,
  },
  {
    name: "phone",
    viewport: { width: 390, height: 844 },
    touch: true,
    short: false,
  },
  {
    name: "short 200%",
    viewport: { width: 390, height: 844 },
    touch: true,
    short: true,
  },
]) {
  test.describe(`Fix text wait ${name}`, () => {
    test.use({ viewport, hasTouch: touch, reducedMotion: "reduce" });
    test("explains an ordinary held correction", async ({ page }, info) => {
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        let field;
        let list;
        if (touch) {
          await phone.showText(page);
          ({ list, field } = await doubleTapFirstMy(page));
        } else {
          list = await openScript(page);
          const word = list
            .getByRole("button", { name: /^my(?: \(.*\))?$/ })
            .first();
          await word.focus();
          await page.keyboard.press("F2");
          field = list.getByRole("textbox", { name: "Fix text", exact: true });
        }
        await expect(field).toBeFocused();
        if (short) {
          await page.setViewportSize({ width: 320, height: 568 });
          await page.locator("html").evaluate((el) => {
            el.style.fontSize = "32px";
          });
        }
        await field.fill("My");
        const before = await controlGeometry(field);
        let finish!: () => void;
        const held = new Promise<void>((resolve) => {
          finish = resolve;
        });
        const commands: unknown[] = [];
        const response = page.waitForResponse(
          (r) =>
            r.url().includes("/api/document/command") &&
            r.request().postDataJSON()?.type === "CorrectTranscriptWord",
        );
        await page.route("**/api/document/command**", async (route) => {
          const command = route.request().postDataJSON();
          if (command?.type === "CorrectTranscriptWord") {
            commands.push(command.payload);
            await held;
          }
          await route.continue();
        });
        try {
          await field.press("Enter");
          await expect.poll(() => commands.length).toBe(1);
          await expect(field).toHaveJSProperty("readOnly", true);
          await expect(field).toBeFocused();
          const wait = list.getByText("Saving this change…", { exact: true });
          await expect(wait).toHaveClass("sr-only");
          await expect(field).toHaveAccessibleDescription(
            "Saving this change…",
          );
          const cancel = list.getByRole("button", { name: "Cancel fix" });
          await expect(cancel).toHaveAccessibleDescription(
            "Saving this change…",
          );
          await expect(cancel).toHaveAttribute("aria-disabled", "true");
          await field.press("Enter");
          await field.press("Escape");
          expect(commands).toHaveLength(1);
          await expect(field).toHaveValue("My");
          await expect(field).toBeFocused();
          const status = page
            .locator(".sys-save")
            .filter({ hasText: /^Saving$/ });
          await expect(status).toHaveCount(1);
          const ring = status.locator("svg");
          await expect(ring).toBeVisible();
          const heldField = await controlGeometry(field);
          const heldRing = await controlGeometry(ring);
          await info.attach("held-geometry", {
            body: JSON.stringify({ before, heldField, heldRing }),
            contentType: "application/json",
          });
          for (const dimension of ["x", "y", "width", "height"] as const) {
            expect(heldField.rect[dimension]).toBeCloseTo(
              before.rect[dimension],
              0,
            );
          }
          expect(heldField.hitsControl).toBe(before.hitsControl);
          expect(heldField.fullyVisible).toBe(before.fullyVisible);
          expect(heldRing.fullyVisible).toBe(true);
          expect(heldRing.hitsControl).toBe(true);
          await expectPageAxeClean(page, ".sys-script");
          await page.screenshot({ path: info.outputPath("held.png") });
        } finally {
          finish();
        }
        expect((await response).ok()).toBe(true);
        await expect(field).toHaveCount(0);
        await expect(
          list.getByText("Saving this change…", {
            exact: true,
          }),
        ).toHaveCount(0);
        await expect(
          list.getByRole("button", { name: /^My(?: \(.*\))?$/ }).first(),
        ).toBeVisible();
        expect(commands).toHaveLength(1);
        expect(activeWordText(projectPath, "reference", 0)).toBe("My");
      });
    });
  });
}

const SIDEWAYS_PHONES = [
  { name: "844x390", width: 844, height: 390 },
  { name: "932x430", width: 932, height: 430 },
] as const;
const SIDEWAYS_WORDS = 12;
const SIDEWAYS_SCROLLS = [0, 30, 40, 120, 240] as const;

async function tapCentre(page: Page, locator: ReturnType<Page["locator"]>) {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  await page.touchscreen.tap(box!.x + box!.width / 2, box!.y + box!.height / 2);
}

for (const cell of SIDEWAYS_PHONES) {
  test.describe(`Script header and word bar on a phone held sideways at ${cell.name}`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      reducedMotion: "reduce",
    });

    test("a tap on a header control with a word selected runs that control and no command, at every scroll", async ({
      page,
    }) => {
      test.setTimeout(240000);
      await withShareableProject(async (projectPath) => {
        await page.addInitScript(() => {
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
        });
        await openProject(page, projectPath);
        await phone.showText(page);
        const header = page.locator(".sys-script-header");
        const bar = page.locator(
          '[role="toolbar"][aria-label="Selection actions"]',
        );
        const word = page
          .locator(".sys-script-body")
          .getByRole("button", { name: /^my(?: \(.*\))?$/ })
          .first();
        await withDocumentCommandTypes(page, async (commands) => {
          for (const at of SIDEWAYS_SCROLLS) {
            for (const label of [
              "Find in transcript",
              "Follow the playhead",
              "Show cut text",
              "Clear selection",
            ]) {
              await scriptScrollTo(page, 0);
              await word.scrollIntoViewIfNeeded();
              if ((await word.getAttribute("data-selected")) === null)
                await selectWord(page, word);
              await expect(word).toHaveAttribute("data-selected", "");
              await scriptScrollTo(page, at);
              const isShort = await page.evaluate(() =>
                document.documentElement.hasAttribute("data-frame-short"),
              );
              await expect
                .poll(
                  async () => {
                    const first = await bar.boundingBox();
                    await page.evaluate(
                      () =>
                        new Promise<void>((done) =>
                          requestAnimationFrame(() =>
                            requestAnimationFrame(() => done()),
                          ),
                        ),
                    );
                    const second = await bar.boundingBox();
                    return first !== null && first.y === second?.y;
                  },
                  { message: `bar settles at scroll ${at}` },
                )
                .toBe(true);
              if (isShort && at > 0) {
                const visibleOverlap = await page.evaluate(() => {
                  const barEl = document.querySelector(
                    '[role="toolbar"][aria-label="Selection actions"]',
                  );
                  const bodyEl = document.querySelector(".sys-script-body");
                  const headerEl = document.querySelector(".sys-script-header");
                  if (!barEl || !bodyEl || !headerEl) return false;
                  const b = barEl.getBoundingClientRect();
                  const p = bodyEl.getBoundingClientRect();
                  const h = headerEl.getBoundingClientRect();
                  const visTop = Math.max(p.top, h.top);
                  const visBottom = Math.min(p.bottom, h.bottom);
                  if (visBottom <= visTop) return false;
                  return (
                    b.left < h.right &&
                    b.right > h.left &&
                    b.top < visBottom &&
                    b.bottom > visTop
                  );
                });
                expect(
                  visibleOverlap,
                  `bar overlaps visible script header at scroll ${at}`,
                ).toBe(false);
                continue;
              }
              const control = header.getByRole("button", {
                name: label,
                exact: true,
              });
              const pressed = await control.getAttribute("aria-pressed");
              await tapCentre(page, control);
              if (label === "Clear selection")
                await expect(word).not.toHaveAttribute("data-selected", "");
              else if (pressed !== null)
                await expect(
                  control,
                  `${label} at scroll ${at}`,
                ).toHaveAttribute(
                  "aria-pressed",
                  pressed === "true" ? "false" : "true",
                );
              else await expect(page.getByRole("searchbox")).toBeVisible();
              await page.keyboard.press("Escape");
              await scriptScrollTo(page, 0);
              await page.keyboard.press("Escape");
            }
          }
          expect(commands).toEqual([]);
        });
      });
    });

    test("a double tap on each of the first words opens Fix text", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await phone.showText(page);
        const list = page.locator(".sys-script-body");
        const words = list.locator(".sys-script-word");
        for (let index = 0; index < SIDEWAYS_WORDS; index += 1) {
          const word = words.nth(index);
          await word.scrollIntoViewIfNeeded();
          await tapCentre(page, word);
          await tapCentre(page, word);
          const field = list.getByRole("textbox", { name: "Fix text" });
          await expect(field, `word ${index}`).toBeFocused();
          await field.press("Escape");
          await expect(field).toHaveCount(0);
          await page.keyboard.press("Escape");
        }
      });
    });

    test("the one-time hint keeps its Dismiss button reachable beside the bar", async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await phone.showText(page);
        const word = page.locator(".sys-script-body .sys-script-word").first();
        await selectWord(page, word);
        const dismiss = page.locator(".sys-coach-tip--at button");
        await expect(dismiss.first()).toBeVisible();
        const reach = await dismiss.first().evaluate((el) => {
          const r = el.getBoundingClientRect();
          const hit = document.elementFromPoint(
            r.left + r.width / 2,
            r.top + r.height / 2,
          );
          return hit !== null && el.contains(hit);
        });
        expect(reach).toBe(true);
      });
    });
  });
}

const STAGE_TABS = ["Record", "Prepare", "Review", "Deliver", "Edit"] as const;
const LOW_WORD = 8;

test.describe("A word selected low in the Script, scrolled out below, at 1180x600 and 200% text", () => {
  test.use({
    viewport: { width: 1180, height: 600 },
    hasTouch: true,
    reducedMotion: "reduce",
  });

  for (const tab of STAGE_TABS) {
    test(`a tap on ${tab} in the stage switcher runs only that control`, async ({
      page,
    }) => {
      await withShareableProject(async (projectPath) => {
        await page.addInitScript(() => {
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
        });
        await openProject(page, projectPath);
        await setRootFontSize(page, 32);
        const word = page
          .locator(".sys-script-body .sys-script-word")
          .nth(LOW_WORD);
        await word.scrollIntoViewIfNeeded();
        await selectWord(page, word);
        await expect(word).toHaveAttribute("data-selected", "");
        await scriptScrollTo(page, 0);
        await expect(
          page.locator('[role="toolbar"][aria-label="Selection actions"]'),
        ).toBeVisible();
        await withDocumentCommandTypes(page, async (commands) => {
          const menu = page.getByRole("button", { name: /^Stage menu, / });
          if (await menu.isVisible()) {
            await tapCentre(page, menu);
            const item = page.getByRole("menuitem", {
              name: new RegExp(`^${tab}\\b`),
            });
            await tapCentre(page, item);
          } else {
            const target = page.locator(".sys-stage-list").getByText(tab, {
              exact: true,
            });
            await tapCentre(page, target);
          }
          if (tab !== "Edit")
            await expect(page.locator(".edit-workspace")).toHaveCount(0);
          expect(commands).toEqual([]);
        });
      });
    });
  }
});

// ux/pages/mobile.md: where two tracks fit only without the Script, as on a
// sideways phone at 200% text, the pane is not drawn and Script focus opens it.
async function openScriptFocus(page: Page) {
  await page.keyboard.press("Shift+T");
  await expect(page.locator(".edit-workspace--script-focus")).toBeVisible();
  await page.getByRole("button", { name: "Dismiss" }).tap();
}

async function leaveScriptFocus(page: Page) {
  await page.keyboard.press("Shift+T");
  await expect(page.locator(".edit-workspace--script-focus")).toHaveCount(0);
  await expect(page.locator(".sys-script-body")).toBeHidden();
}

const BAND_SCROLLS = [0, 40, 120, 240, 600] as const;
const EDIT_DOCK = '[role="toolbar"][aria-label="Edit actions"]';
const FLOATING_BAR = '[role="toolbar"][aria-label="Selection actions"]';

for (const cell of SIDEWAYS_PHONES) {
  test.describe(`A word selected on a phone held sideways at ${cell.name} and 200% text`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      reducedMotion: "reduce",
    });

    test("the actions dock where no floating bar fits, clear of the word, handles, hint, header buttons and app chrome, and Cut runs", async ({
      page,
    }) => {
      test.setTimeout(240000);
      await withShareableProject(async (projectPath) => {
        await openProject(page, projectPath);
        await openScript(page);
        await setRootFontSize(page, 32);
        await expect(page.locator(".sys-script-body")).toBeHidden();
        await openScriptFocus(page);
        const word = page
          .locator(".sys-script-body .sys-script-word")
          .nth(SIDEWAYS_WORDS);
        // The dock mounts where a low word is held; lifting must not press it.
        await withDocumentCommandTypes(page, async (commands) => {
          await selectWord(page, word);
          await expect(word).toHaveAttribute("data-selected", "");
          expect(commands).toEqual([]);
        });
        await expect(page.locator(FLOATING_BAR)).toHaveCount(0);
        const dock = page.locator(EDIT_DOCK);
        await expect(dock).toBeVisible();
        for (const at of BAND_SCROLLS) {
          await scriptScrollTo(page, at);
          await page.evaluate(
            () =>
              new Promise<void>((done) =>
                requestAnimationFrame(() =>
                  requestAnimationFrame(() => done()),
                ),
              ),
          );
          const overlaps = await page.evaluate((selector) => {
            const rect = (el: Element) => el.getBoundingClientRect();
            const hit = (a: DOMRect, b: DOMRect) =>
              a.left < b.right &&
              a.right > b.left &&
              a.top < b.bottom &&
              a.bottom > b.top;
            const bar = document.querySelector(selector);
            if (!bar) return ["no dock"];
            const box = rect(bar);
            const body = document.querySelector(".sys-script-body");
            const pane = body ? rect(body) : null;
            const shown = (el: Element) => {
              const r = rect(el);
              if (!el.closest(".sys-script-body"))
                return r.height > 0 ? r : null;
              if (!pane) return null;
              const top = Math.max(r.top, pane.top);
              const bottom = Math.min(r.bottom, pane.bottom);
              return bottom > top
                ? new DOMRect(r.left, top, r.width, bottom - top)
                : null;
            };
            const found: string[] = [];
            if (pane && pane.bottom > box.top + 0.5)
              found.push("sys-script-body-under-dock");
            const chrome = [
              "header.sys-app-header-host",
              '[aria-label="Player"]',
            ];
            for (const sel of chrome) {
              const el = document.querySelector(sel);
              if (el && hit(box, rect(el))) found.push(sel);
            }
            for (const el of document.querySelectorAll(
              ".sys-script-header button, .edit-corner button, .sys-coach-tip, .sys-handle, .sys-script-word[data-selected]",
            )) {
              const r = shown(el);
              if (r && hit(box, r)) found.push(el.className.toString());
            }
            return found;
          }, EDIT_DOCK);
          expect(overlaps, `scroll ${at}`).toEqual([]);
        }
        await withDocumentCommandTypes(page, async (commands) => {
          const cut = dock.getByRole("button", { name: /^Cut/ });
          await expect(cut).toBeVisible();
          await cut.tap();
          await expect.poll(() => commands.length).toBeGreaterThan(0);
        });
      });
    });
  });
}

const DOCK_CELLS = [
  { name: "844x390", width: 844, height: 390, scriptYields: true },
  { name: "932x430", width: 932, height: 430, scriptYields: true },
  { name: "1024x450", width: 1024, height: 450, scriptYields: false },
] as const;

async function longPressWord(
  page: Page,
  at: { x: number; y: number; key: string },
) {
  await longPressAt(
    page,
    { x: at.x, y: at.y },
    page.locator(`.sys-script-word[data-word-key="${at.key}"]`),
  );
}

async function reachable(
  page: Page,
  selector: string,
  skip = "",
): Promise<{ x: number; y: number; key: string } | null> {
  return page.evaluate(
    ([sel, skipSel]) => {
      const nodes = [...document.querySelectorAll<HTMLElement>(sel)];
      for (const node of nodes.slice(0, 40)) {
        if (skipSel && node.matches(skipSel)) continue;
        node.scrollIntoView({ block: "center", inline: "center" });
        const r = node.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        const x = (r.left + r.right) / 2;
        const mid = (r.top + r.bottom) / 2;
        let best: number | null = null;
        for (
          let y = Math.max(r.top, 0) + 1;
          y < Math.min(r.bottom, innerHeight);
          y += 4
        ) {
          const top = document.elementFromPoint(x, y);
          if (
            x >= 0 &&
            x <= innerWidth &&
            top &&
            node.contains(top) &&
            (best === null || Math.abs(y - mid) < Math.abs(best - mid))
          )
            best = y;
        }
        if (best !== null)
          return {
            x,
            y: best,
            key:
              node.dataset.wordKey ?? node.getAttribute("data-clip-id") ?? "",
          };
      }
      return null;
    },
    [selector, skip],
  );
}

for (const cell of DOCK_CELLS) {
  test.describe(`Real taps at ${cell.name} and 200% text`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      reducedMotion: "reduce",
    });

    async function ready(page: Page, projectPath: string) {
      await page.addInitScript(() => {
        localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      });
      await openProject(page, projectPath);
      await openScript(page);
      await setRootFontSize(page, 32);
      await showScript(page);
    }

    async function showScript(page: Page) {
      const body = page.locator(".sys-script-body");
      if (!cell.scriptYields) return expect(body).toBeVisible();
      await expect(body).toBeHidden();
      await openScriptFocus(page);
    }

    async function showTimeline(page: Page) {
      if (cell.scriptYields) await leaveScriptFocus(page);
    }

    test("with nothing selected there is no dock, and a long press selects a word, a tap selects a clip, and shift-drag selects words", async ({
      page,
    }) => {
      test.setTimeout(240000);
      await withShareableProject(async (projectPath) => {
        await ready(page, projectPath);
        await expect(page.locator(EDIT_DOCK)).toHaveCount(0);
        const padding = () =>
          page
            .locator(".stage-frame-body")
            .evaluate((node) => getComputedStyle(node).marginBottom);
        const base = await padding();
        const word = await reachable(page, ".sys-script-word");
        expect(word, "a word is hit-testable at rest").not.toBeNull();
        await longPressWord(page, word!);
        await expect(
          page.locator(`.sys-script-word[data-word-key="${word!.key}"]`),
        ).toHaveAttribute("data-selected", "");
        await page.keyboard.press("Escape");
        await expect(page.locator(EDIT_DOCK)).toHaveCount(0);
        await showTimeline(page);
        const clip = await reachable(page, ".clip-hit");
        expect(clip, "a clip is hit-testable at rest").not.toBeNull();
        await page.touchscreen.tap(clip!.x, clip!.y);
        await expect(page.locator(".clip-block.selected")).toHaveCount(1);
        await expect(page.locator(EDIT_DOCK)).toHaveCount(0);
        expect(await padding()).toBe(base);
        await page.keyboard.press("Escape");
        await showScript(page);
        const first = await reachable(page, ".sys-script-word");
        const second = await reachable(
          page,
          ".sys-script-word",
          `[data-word-key="${first?.key}"]`,
        );
        expect(first && second).toBeTruthy();
        await page.mouse.move(first!.x, first!.y);
        await page.keyboard.down("Shift");
        await page.mouse.down();
        await page.mouse.move(second!.x, second!.y, { steps: 4 });
        await page.mouse.up();
        await page.keyboard.up("Shift");
        await expect(
          page.locator(".sys-script-word[data-selected]").first(),
        ).toBeVisible();
      });
    });

    test("with a word selected the dock appears clear of everything, Escape removes it and its padding, and another word can be tapped", async ({
      page,
    }) => {
      test.setTimeout(240000);
      await withShareableProject(async (projectPath) => {
        await ready(page, projectPath);
        const base = await page
          .locator(".stage-frame-body")
          .evaluate((node) => getComputedStyle(node).marginBottom);
        const word = await reachable(page, ".sys-script-word");
        expect(word).not.toBeNull();
        await longPressWord(page, word!);
        const dock = page.locator(EDIT_DOCK);
        await expect(dock).toBeVisible();
        const chrome = await page.evaluate((selector) => {
          const bar = document.querySelector(selector);
          if (!bar) return ["no dock"];
          const box = bar.getBoundingClientRect();
          return ["header.sys-app-header-host", '[aria-label="Player"]'].filter(
            (sel) => {
              const el = document.querySelector(sel);
              if (!el) return false;
              const r = el.getBoundingClientRect();
              return (
                box.left < r.right &&
                box.right > r.left &&
                box.top < r.bottom &&
                box.bottom > r.top
              );
            },
          );
        }, EDIT_DOCK);
        expect(chrome).toEqual([]);
        const other = await reachable(
          page,
          ".sys-script-word",
          "[data-selected]",
        );
        expect(other, "another word stays tappable").not.toBeNull();
        await longPressWord(page, other!);
        await expect(
          page.locator(`.sys-script-word[data-word-key="${other!.key}"]`),
        ).toHaveAttribute("data-selected", "");
        await showTimeline(page);
        const clip = await reachable(page, ".clip-hit");
        expect(clip, "a clip stays tappable").not.toBeNull();
        await page.touchscreen.tap(clip!.x, clip!.y);
        await expect(page.locator(".clip-block.selected")).toHaveCount(1);
        await expect(dock).toHaveCount(0);
        await page.keyboard.press("Escape");
        await showScript(page);
        const again = await reachable(page, ".sys-script-word");
        await longPressWord(page, again!);
        await expect(dock).toBeVisible();
        await page.keyboard.press("Escape");
        await expect(dock).toHaveCount(0);
        expect(
          await page
            .locator(".stage-frame-body")
            .evaluate((node) => getComputedStyle(node).marginBottom),
        ).toBe(base);
      });
    });
  });
}

const CONTROL_INSETS = [2, 4, 8, 16] as const;

const SHORT_CELLS = [
  { name: "800x300", width: 800, height: 300, scriptYields: false },
  { name: "800x320", width: 800, height: 320, scriptYields: false },
  { name: "800x330", width: 800, height: 330, scriptYields: false },
  { name: "800x360", width: 800, height: 360, scriptYields: false },
  { name: "780x360", width: 780, height: 360, scriptYields: false },
  { name: "915x340", width: 915, height: 340, scriptYields: false },
  { name: "768x340", width: 768, height: 340, scriptYields: false },
] as const;

for (const cell of [...DOCK_CELLS, ...SHORT_CELLS]) {
  test.describe(`The dock keeps to its box at ${cell.name} and 200% text`, () => {
    test.use({
      viewport: { width: cell.width, height: cell.height },
      hasTouch: true,
      reducedMotion: "reduce",
    });

    test("every dock button and the grip lie inside the dock, the dock meets no chrome, and the top edge and corners of every Player and header control still reach that control", async ({
      page,
    }) => {
      test.setTimeout(240000);
      await withShareableProject(async (projectPath) => {
        await page.addInitScript(() => {
          localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
        });
        await openProject(page, projectPath);
        await openScript(page);
        await setRootFontSize(page, 32);
        if (cell.scriptYields) {
          await expect(page.locator(".sys-script-body")).toBeHidden();
          await openScriptFocus(page);
        }
        const marginOf = () =>
          page
            .locator(".stage-frame-body")
            .evaluate((node) => getComputedStyle(node).marginBottom);
        const base = await marginOf();
        const word = await reachable(page, ".sys-script-word");
        expect(word).not.toBeNull();
        await longPressWord(page, word!);
        const dock = page.locator(EDIT_DOCK);
        await expect(dock).toBeVisible();
        await page.evaluate(
          () =>
            new Promise<void>((done) =>
              requestAnimationFrame(() => requestAnimationFrame(() => done())),
            ),
        );
        const report = await page.evaluate(
          ([selector, insets]) => {
            const bar = document.querySelector(selector);
            if (!bar)
              return {
                outside: ["no dock"],
                chrome: [],
                missed: [],
                fits: false,
              };
            const box = bar.getBoundingClientRect();
            const slack = 0.5;
            const outside: string[] = [];
            for (const el of bar.querySelectorAll("*")) {
              if (el.closest(".sys-actions-dock-label")) continue;
              const r = el.getBoundingClientRect();
              if (r.width === 0 || r.height === 0) continue;
              if (
                r.top < box.top - slack ||
                r.bottom > box.bottom + slack ||
                r.right > box.right + slack
              )
                outside.push(`inside:${el.className}`);
            }
            const cutBox = bar
              .querySelector("button.primary, .sys-actions-primary--dock")
              ?.getBoundingClientRect();
            if (!cutBox || cutBox.width < 44 - slack)
              outside.push("cut-narrow");
            for (const el of bar.querySelectorAll("button")) {
              const r = el.getBoundingClientRect();
              if (r.width === 0 || r.height === 0) continue;
              if (
                r.left < box.left - slack ||
                r.right > box.right + slack ||
                r.top < box.top - slack ||
                r.bottom > box.bottom + slack
              )
                outside.push(
                  el.getAttribute("aria-label") ?? el.className.toString(),
                );
              if (r.height < 44 - slack) outside.push(`short:${el.className}`);
            }
            const regions = [
              document.querySelector("header.sys-app-header-host"),
              document.querySelector('[aria-label="Player"]'),
            ];
            const chrome: string[] = [];
            const headerBottom =
              regions[0]?.getBoundingClientRect().bottom ?? 0;
            const playerTop =
              regions[1]?.getBoundingClientRect().top ?? innerHeight;
            const fits = playerTop - headerBottom >= box.height;
            for (const region of fits ? regions : []) {
              if (!region) continue;
              const r = region.getBoundingClientRect();
              if (
                box.left < r.right &&
                box.right > r.left &&
                box.top < r.bottom &&
                box.bottom > r.top
              )
                chrome.push(region.className.toString() || "Player");
            }
            const missed: string[] = [];
            const controls = [
              ...document.querySelectorAll(
                'header.sys-app-header-host :is(button, a, [role="tab"]), [aria-label="Player"] :is(button, a, [role="slider"])',
              ),
            ];
            for (const control of controls) {
              const r = control.getBoundingClientRect();
              if (r.width === 0 || r.height === 0) continue;
              const cx = (r.left + r.right) / 2;
              const points: [number, number][] = [];
              for (const d of insets) {
                if (d < r.height / 2) points.push([cx, r.top + d]);
              }
              const k = 4;
              if (r.width > 2 * k && r.height > 2 * k)
                points.push(
                  [r.left + k, r.top + k],
                  [r.right - k, r.top + k],
                  [r.left + k, r.bottom - k],
                  [r.right - k, r.bottom - k],
                );
              for (const [x, y] of points) {
                if (x < 0 || y < 0 || x >= innerWidth || y >= innerHeight)
                  continue;
                const hit = document.elementFromPoint(x, y);
                if (!hit || !control.contains(hit)) {
                  if (hit && bar.contains(hit))
                    missed.push(
                      `${control.getAttribute("aria-label") ?? control.textContent?.trim().slice(0, 12)}@${Math.round(x)},${Math.round(y)}`,
                    );
                }
              }
            }
            const headerHeight =
              regions[0]?.getBoundingClientRect().height ?? 0;
            const playerHeight =
              regions[1]?.getBoundingClientRect().height ?? 0;
            return {
              outside,
              chrome,
              missed: fits ? missed : [],
              fits,
              headerHeight,
              playerHeight,
              shortFrame:
                document.documentElement.hasAttribute("data-frame-short"),
            };
          },
          [EDIT_DOCK, CONTROL_INSETS] as const,
        );
        expect(report.fits).toBe(true);
        if (report.shortFrame) {
          expect(report.headerHeight).toBeLessThanOrEqual(48.5);
          expect(report.playerHeight).toBeLessThanOrEqual(48.5);
        }
        expect(report.outside).toEqual([]);
        expect(report.chrome).toEqual([]);
        expect(report.missed).toEqual([]);
        const other = await reachable(
          page,
          ".sys-script-word",
          "[data-selected]",
        );
        expect(other, "another word stays reachable").not.toBeNull();
        await page.keyboard.press("Escape");
        await expect(dock).toHaveCount(0);
        expect(await marginOf()).toBe(base);
      });
    });
  });
}

test.describe("Short-frame band sweep at 800px and 200% text", () => {
  test.use({
    viewport: { width: 800, height: 300 },
    hasTouch: true,
    reducedMotion: "reduce",
  });

  test("across 300..460px height the compact chrome, dock buttons, reachable words, and Player hold simultaneously", async ({
    page,
  }) => {
    test.setTimeout(240000);
    await withShareableProject(async (projectPath) => {
      await page.addInitScript(() => {
        localStorage.setItem("sharecut.coachTipSeen.selectionHandles", "1");
      });
      await openProject(page, projectPath);
      await openScript(page);
      await setRootFontSize(page, 32);
      const yielded: number[] = [];
      for (const height of [300, 320, 330, 340, 360, 390, 420, 450, 460]) {
        await page.setViewportSize({ width: 800, height });
        await expect(page.locator("html")).toHaveAttribute(
          "data-frame-short",
          "",
        );
        await page.evaluate(
          () =>
            new Promise<void>((done) =>
              requestAnimationFrame(() => requestAnimationFrame(() => done())),
            ),
        );
        const yields = await page.locator(".sys-script-body").isHidden();
        if (yields) {
          yielded.push(height);
          await openScriptFocus(page);
        }
        const word = await reachable(page, ".sys-script-word");
        expect(word, `word reachable at height ${height}`).not.toBeNull();
        await longPressWord(page, word!);
        const dock = page.locator(EDIT_DOCK);
        await expect(dock).toBeVisible();
        await expect(page.locator(FLOATING_BAR)).toHaveCount(0);
        const metrics = await page.evaluate((selector) => {
          const header = document.querySelector("header.sys-app-header-host");
          const player = document.querySelector('[aria-label="Player"]');
          const bar = document.querySelector(selector);
          const headerRect = header?.getBoundingClientRect();
          const playerRect = player?.getBoundingClientRect();
          const barRect = bar?.getBoundingClientRect();
          const scriptRect = document
            .querySelector(".edit-script")
            ?.getBoundingClientRect();
          const shortButtons = [...(bar?.querySelectorAll("button") ?? [])]
            .map((btn) => btn.getBoundingClientRect())
            .filter((r) => r.width > 0 && r.height > 0 && r.height < 43.5);
          return {
            headerHeight: headerRect?.height ?? 0,
            playerHeight: playerRect?.height ?? 0,
            headerBottom: headerRect?.bottom ?? 0,
            playerTop: playerRect?.top ?? 0,
            barTop: barRect?.top ?? 0,
            barBottom: barRect?.bottom ?? 0,
            scriptBottom: scriptRect?.bottom ?? 0,
            playerVisible:
              !!playerRect &&
              playerRect.height >= 43.5 &&
              playerRect.bottom <= window.innerHeight + 0.5,
            shortButtons: shortButtons.length,
          };
        }, EDIT_DOCK);
        expect(
          metrics.headerHeight,
          `header height at ${height}`,
        ).toBeLessThanOrEqual(48.5);
        expect(
          metrics.playerHeight,
          `player height at ${height}`,
        ).toBeLessThanOrEqual(48.5);
        expect(metrics.playerVisible, `player visible at ${height}`).toBe(true);
        expect(
          metrics.barTop,
          `dock top >= header bottom at ${height}`,
        ).toBeGreaterThanOrEqual(metrics.headerBottom - 0.5);
        expect(
          metrics.barBottom,
          `dock bottom <= player top at ${height}`,
        ).toBeLessThanOrEqual(metrics.playerTop + 0.5);
        expect(
          Math.abs(metrics.scriptBottom - metrics.barTop),
          `no double-reserved gap between Script and dock at ${height}`,
        ).toBeLessThanOrEqual(1.5);
        expect(metrics.shortButtons, `dock buttons >= 44px at ${height}`).toBe(
          0,
        );
        const other = await reachable(
          page,
          ".sys-script-word",
          "[data-selected]",
        );
        expect(other, `another word reachable at ${height}`).not.toBeNull();
        if (yields) await leaveScriptFocus(page);
        const clip = await reachable(page, ".clip-hit");
        expect(clip, `clip reachable at ${height}`).not.toBeNull();
        await page.keyboard.press("Escape");
        await expect(dock).toHaveCount(0);
      }
      expect(yielded, "heights where the Script gives up its pane").toEqual([
        390, 420, 450, 460,
      ]);
    });
  });
});

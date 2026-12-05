import fs from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { expectPageAxeClean } from "./axe";
import { postDocumentCommand, postHistoryMove } from "./documentCommand";
import { e2eProjectPath } from "./env";
import { controlGeometry } from "./inspectorResponsiveEvidence";
import { expectNoHorizontalScroll } from "./modelsMock";
import { withShareableProject } from "./shareableProject";
import { openProject, phone } from "./stageNav";
import { openScript, withDocumentCommandTypes } from "./transcriptEdit";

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
            .locator('.sys-save[role="status"]')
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
        const doc = JSON.parse(fs.readFileSync(projectPath, "utf8"));
        expect(
          doc.transcripts.per_track.find(
            (item: { track_id: string }) => item.track_id === "reference",
          ).words[0].text,
        ).toBe("My");
      });
    });
  });
}

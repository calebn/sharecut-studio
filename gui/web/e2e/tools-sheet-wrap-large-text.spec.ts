import { expect, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { setRootFontSize } from "./rootFontSize";
import { openProject, openToolsIfFolded, phone } from "./stageNav";
import { openScript, selectWord } from "./transcriptEdit";

const SIZES = [
  { width: 320, height: 640 },
  { width: 375, height: 667 },
] as const;

const LARGE_TEXT_ROOT_PX = 32;

for (const { width, height } of SIZES) {
  test.describe(`Tools sheet at 200% text, ${width}x${height}`, () => {
    test.use({ hasTouch: true, viewport: { width, height } });

    test("a selected word keeps Hear, Fix text and Comment one tap away", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await phone.showText(page);
      const list = await openScript(page);
      await setRootFontSize(page, LARGE_TEXT_ROOT_PX);
      await selectWord(page, list.locator(".sys-script-word").nth(3));
      await expect(
        list.locator(".sys-script-word[data-selected]"),
      ).not.toHaveCount(0);
      await expect(async () => {
        expect(await openToolsIfFolded(page)).toBe(true);
      }).toPass();
      const sheet = page.getByRole("dialog", { name: "Tools" });
      const actions = sheet.getByRole("toolbar", { name: "Edit actions" });
      for (const name of [/^Hear/, /^Fix text/, /^Comment/]) {
        const button = actions.getByRole("button", { name });
        await button.scrollIntoViewIfNeeded();
        await expect(button).toBeVisible();
        const hit = await button.evaluate(
          (el, dialog) => {
            const box = el.getBoundingClientRect();
            const top = document
              .elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)
              ?.closest("button");
            return {
              sameButton: top === el,
              insideTools: !!top && dialog.contains(top),
              tall: box.height >= 44 && box.width >= 44,
            };
          },
          await sheet.elementHandle(),
        );
        expect(hit, String(name)).toEqual({
          sameButton: true,
          insideTools: true,
          tall: true,
        });
      }
      await actions.getByRole("button", { name: /^Comment/ }).tap();
      await expect(sheet).toBeHidden();
    });

    test("a selected clip keeps every verb and the end controls tappable", async ({
      page,
    }) => {
      await openProject(page, e2eProjectPath);
      await phone.showTimeline(page);
      await setRootFontSize(page, LARGE_TEXT_ROOT_PX);
      await page.locator(".clip-hit").first().tap();
      await expect(async () => {
        expect(await openToolsIfFolded(page)).toBe(true);
      }).toPass();
      const sheet = page.getByRole("dialog", { name: "Tools" });
      const buttons = sheet
        .getByRole("toolbar", { name: "Edit actions" })
        .getByRole("button");
      await expect(buttons.first()).toBeVisible();
      const covered: (string | null)[] = [];
      for (const button of await buttons.all()) {
        await button.scrollIntoViewIfNeeded();
        const free = await button.evaluate((el) => {
          const box = el.getBoundingClientRect();
          const top = document.elementFromPoint(
            box.x + box.width / 2,
            box.y + box.height / 2,
          );
          return !!top && el.contains(top);
        });
        if (!free) covered.push(await button.textContent());
      }
      expect(covered).toEqual([]);
    });
  });
}

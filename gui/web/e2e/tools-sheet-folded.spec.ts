import { expect, type Page, test } from "@playwright/test";
import { e2eProjectPath } from "./env";
import { openPhoneTimeline } from "./phoneTimeline";
import { setRootFontSize } from "./rootFontSize";
import { openProject, openToolsIfFolded, phone } from "./stageNav";

const FOLDED = [
  { name: "667x375 r16", width: 667, height: 375, root: 16 },
  { name: "320x640 r24", width: 320, height: 640, root: 24 },
  { name: "390x844 r24", width: 390, height: 844, root: 24 },
] as const;

const heightOf = (page: Page) =>
  page
    .getByRole("slider", { name: "Sheet height" })
    .getAttribute("aria-valuetext");

async function openPhoneEdit(
  page: Page,
  size: { width: number; height: number },
  root: number,
) {
  await page.setViewportSize(size);
  await openProject(page, e2eProjectPath);
  await openPhoneTimeline(page);
  await setRootFontSize(page, root);
  const clip = page.locator(".clip-hit").first();
  await clip.tap();
  await expect(clip).toHaveAttribute("aria-pressed", "true");
}

for (const { name, width, height, root } of FOLDED) {
  test.describe(`Tools sheet on a folded phone frame ${name}`, () => {
    test.use({ hasTouch: true, viewport: { width, height } });

    test("opens full, and Inspect and the dock verbs hit-test to their own buttons", async ({
      page,
    }, info) => {
      await openPhoneEdit(page, { width, height }, root);
      await expect(async () => {
        expect(await openToolsIfFolded(page)).toBe(true);
      }).toPass();
      const sheet = page.getByRole("dialog", { name: "Tools" });
      await expect.poll(() => heightOf(page)).toBe("Full height");
      const actions = sheet.getByRole("toolbar", { name: "Edit actions" });
      const named = async (verb: "Hear" | "Cut") =>
        (await actions
          .getByRole("button", { name: new RegExp(`^${verb}`) })
          .count()) > 0
          ? new RegExp(`^${verb}`)
          : "More";
      const names = new Set<string | RegExp>([
        "Inspect",
        await named("Hear"),
        await named("Cut"),
      ]);
      const verbs = [...names].map((name) =>
        actions.getByRole("button", {
          name,
          exact: name === "More" || name === "Inspect",
        }),
      );
      for (const button of verbs) {
        await button.scrollIntoViewIfNeeded();
        const hit = await button.evaluate(
          (el, dialog) => {
            const box = el.getBoundingClientRect();
            const top = document
              .elementFromPoint(box.x + box.width / 2, box.y + box.height / 2)
              ?.closest("button");
            return {
              sameButton: top === el,
              insideTools: !!top && dialog.contains(top),
            };
          },
          await sheet.elementHandle(),
        );
        expect(hit, await button.innerText()).toEqual({
          sameButton: true,
          insideTools: true,
        });
      }
      await info.attach(`tools-${name}`, {
        body: await page.screenshot(),
        contentType: "image/png",
      });
    });
  });
}

test.describe("Tools sheet off a folded frame", () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test("has no Tools button, and Mix opens at half", async ({ page }) => {
    await openPhoneEdit(page, { width: 390, height: 844 }, 16);
    await expect(page.getByRole("button", { name: /^Tools/ })).toHaveCount(0);
    await phone.openMix(page);
    expect(await heightOf(page)).toBe("Half height");
  });
});

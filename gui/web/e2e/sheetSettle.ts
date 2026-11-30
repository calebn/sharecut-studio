import type { Locator } from "@playwright/test";

export async function settleSheet(sheet: Locator): Promise<void> {
  await sheet.evaluate(async (element) => {
    await Promise.all(
      element.getAnimations({ subtree: true }).map((a) => a.finished),
    );
  });
}

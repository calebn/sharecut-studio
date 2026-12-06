import type { Locator } from "@playwright/test";
import { settleAnimations } from "./motion";

export async function settleSheet(sheet: Locator): Promise<void> {
  await settleAnimations(sheet, { subtree: true });
}

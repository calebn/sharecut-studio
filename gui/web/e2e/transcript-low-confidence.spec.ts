import { test } from "@playwright/test";
import { checkUnsureWordJumps } from "./unsureWordsFlow";

test.describe("Script unsure-word jump (#634)", () => {
  test("the unsure button visits every low-confidence word in order, wraps and selects each", async ({
    page,
  }) => {
    await checkUnsureWordJumps(page, "chromium-main-1280", "light");
  });
});

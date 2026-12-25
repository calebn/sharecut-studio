import { expect, type Page } from "@playwright/test";

/** The page draws tips only through the engine, and every id a tipped element points at exists. */
export async function expectNoNativeTips(page: Page) {
  const found = await page.evaluate(() => {
    const tipped = [...document.querySelectorAll("[data-tip]")];
    return {
      native: [
        ...document.querySelectorAll("[title]:not(iframe), svg title"),
      ].map((element) => element.outerHTML.slice(0, 120)),
      dangling: tipped
        .flatMap(
          (element) =>
            element.getAttribute("aria-describedby")?.split(/\s+/) ?? [],
        )
        .filter((id) => !document.getElementById(id)),
      tipped: tipped.length,
    };
  });
  expect(found.native).toEqual([]);
  expect(found.dangling).toEqual([]);
  expect(found.tipped).toBeGreaterThan(0);
}

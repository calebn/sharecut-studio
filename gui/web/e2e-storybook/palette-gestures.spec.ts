import { expect, type Page, test } from "@playwright/test";
import { storyUrl } from "./storyUrl";

const STORIES = ["phone", "phone-large-text"] as const;
const SIZES = [
  { width: 320, height: 640 },
  { width: 390, height: 844 },
] as const;
const ROOTS = [16, 24] as const;
const THEMES = ["light", "dark"] as const;

/** Each gesture row's visible text parts, measured: the first is what the hand does, the last is the result. */
const measureRows = (page: Page) =>
  page.evaluate(() => {
    const rect = (el: Element) => {
      const { left, right, top, bottom, width } = el.getBoundingClientRect();
      return { left, right, top, bottom, width };
    };
    return [
      ...document.querySelectorAll<HTMLElement>(
        ".command-palette-gesture-item",
      ),
    ].map((li) => {
      const parts = [...li.querySelectorAll<HTMLElement>("*")].filter(
        (el) =>
          [...el.childNodes].some(
            (n) => n.nodeType === Node.TEXT_NODE && n.textContent?.trim(),
          ) && el.getBoundingClientRect().width > 1,
      );
      const first = parts[0];
      const last = parts[parts.length - 1];
      const clone = last.cloneNode(true) as HTMLElement;
      clone.style.cssText =
        "position:absolute;visibility:hidden;white-space:nowrap;flex:none;inline-size:max-content";
      last.parentElement?.append(clone);
      const resultMaxContent = clone.getBoundingClientRect().width;
      clone.remove();
      const style = getComputedStyle(li);
      return {
        text: li.textContent ?? "",
        li: rect(li),
        parts: parts.map(rect),
        first: rect(first),
        last: rect(last),
        resultMaxContent,
        gap: Number.parseFloat(style.columnGap) || 0,
        contentWidth:
          li.clientWidth -
          Number.parseFloat(style.paddingLeft) -
          Number.parseFloat(style.paddingRight),
      };
    });
  });

type Box = { left: number; right: number; top: number; bottom: number };
const intersect = (a: Box, b: Box) =>
  a.left < b.right - 0.5 &&
  a.right > b.left + 0.5 &&
  a.top < b.bottom - 0.5 &&
  a.bottom > b.top + 0.5;

for (const story of STORIES) {
  for (const size of SIZES) {
    for (const root of ROOTS) {
      for (const theme of THEMES) {
        test(`palette gestures ${story} ${size.width}x${size.height} root ${root}px ${theme}: parts never collide and wrap only when needed`, async ({
          page,
        }) => {
          await page.setViewportSize(size);
          await page.emulateMedia({
            colorScheme: theme,
            reducedMotion: "reduce",
          });
          await page.goto(
            storyUrl(`templates-commandpalette--${story}`, { theme }),
          );
          await expect(
            page.locator(".command-palette-gesture-item").first(),
          ).toBeVisible();
          await page.evaluate((px) => {
            document.documentElement.style.fontSize = `${px}px`;
          }, root);
          await page.evaluate(() => document.fonts.ready);
          const shots = process.env.GEST_SHOTS;
          if (shots && story === "phone") {
            await page
              .locator(".command-palette-gesture-list")
              .scrollIntoViewIfNeeded();
            await page.screenshot({
              path: `${shots}/${process.env.GEST_TAG ?? "run"}-${size.width}x${size.height}-root${root}-${theme}.png`,
            });
          }
          const rows = await measureRows(page);
          expect(rows.length).toBeGreaterThan(0);
          for (const row of rows) {
            const where = `"${row.text}"`;
            for (let i = 0; i < row.parts.length; i++) {
              for (let j = i + 1; j < row.parts.length; j++) {
                expect(
                  intersect(row.parts[i], row.parts[j]),
                  `${where}: parts ${i} and ${j} overlap`,
                ).toBe(false);
              }
              expect(row.parts[i].left, where).toBeGreaterThanOrEqual(
                row.li.left - 0.5,
              );
              expect(row.parts[i].right, where).toBeLessThanOrEqual(
                row.li.right + 0.5,
              );
            }
            if (row.last.top >= row.first.bottom - 1) {
              expect(
                row.first.width + row.gap + row.resultMaxContent,
                `${where}: wrapped though name, gap and result fit one line`,
              ).toBeGreaterThan(row.contentWidth - 0.5);
            }
          }
          const overflow = await page.evaluate(() => ({
            scroll: document.documentElement.scrollWidth,
            client: document.documentElement.clientWidth,
          }));
          expect(overflow.scroll).toBeLessThanOrEqual(overflow.client);
        });
      }
    }
  }
}

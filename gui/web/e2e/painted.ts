import type { Page } from "@playwright/test";

/** Waits for the page to paint. The pointer focus release runs on a frame,
 *  and software WebKit can take seconds to draw one. */
export const painted = (page: Page) =>
  page.evaluate(
    () =>
      new Promise<void>((done) =>
        requestAnimationFrame(() => requestAnimationFrame(() => done())),
      ),
  );

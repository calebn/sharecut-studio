import type { Page } from "@playwright/test";

export async function recordLiveLog(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const timed: { text: string; at: number }[] = [];
    (window as unknown as { __timedLiveLog: typeof timed }).__timedLiveLog =
      timed;
    let bound: Element | null = null;
    let observer: MutationObserver | null = null;
    const bind = () => {
      const region = document.querySelector(
        '.stage-frame > [role="status"][aria-live="polite"][aria-atomic="true"]',
      );
      if (!region || region === bound) return;
      observer?.disconnect();
      bound = region;
      observer = new MutationObserver(() => {
        const text = region.textContent?.trim();
        if (text) {
          timed.push({ text, at: performance.now() });
        }
      });
      observer.observe(region, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    };
    new MutationObserver(bind).observe(document, {
      childList: true,
      subtree: true,
    });
    bind();
  });
}

export async function liveLog(page: Page): Promise<string[]> {
  return (await timedLiveLog(page)).map((entry) => entry.text);
}

export async function timedLiveLog(
  page: Page,
): Promise<{ text: string; at: number }[]> {
  return page.evaluate(() => [
    ...((
      window as unknown as { __timedLiveLog?: { text: string; at: number }[] }
    ).__timedLiveLog ?? []),
  ]);
}

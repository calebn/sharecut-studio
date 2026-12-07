import type { Page } from "@playwright/test";

export async function recordLiveLog(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const spoken: string[] = [];
    (window as unknown as { __liveLog: string[] }).__liveLog = spoken;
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
        if (text) spoken.push(text);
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
  return page.evaluate(() => [
    ...((window as unknown as { __liveLog?: string[] }).__liveLog ?? []),
  ]);
}

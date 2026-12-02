import type { Page } from "@playwright/test";

export const HEIGHT_TOLERANCE_PX = 0.5;

export function heightMatches(
  actual: number,
  expected: number,
  tolerance = HEIGHT_TOLERANCE_PX,
): boolean {
  return Math.abs(actual - expected) <= tolerance;
}

/** What a length token resolves to in pixels, read through a probe element so a rem value is never mistaken for pixels. */
export async function tokenPixels(page: Page, token: string): Promise<number> {
  return page.evaluate((name) => {
    const probe = document.createElement("div");
    probe.style.blockSize = `var(${name})`;
    probe.style.position = "absolute";
    probe.style.visibility = "hidden";
    document.body.append(probe);
    const pixels = probe.getBoundingClientRect().height;
    probe.remove();
    return pixels;
  }, token);
}

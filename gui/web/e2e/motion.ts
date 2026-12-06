import type { Locator } from "@playwright/test";

/**
 * Resolve once the element's running animations finish, e.g. a menu's
 * drop-in: geometry measured mid-translate carries float noise.
 * Uses Promise.allSettled in a bounded loop so cancelled transitions do not
 * reject with AbortError and replacement animations are also awaited.
 */
export async function settleAnimations(
  locator: Locator,
  options?: { subtree?: boolean },
): Promise<void> {
  const subtree = options?.subtree ?? false;
  await locator.evaluate(async (element, includeSubtree) => {
    for (let pass = 0; pass < 4; pass += 1) {
      const running = element
        .getAnimations({ subtree: includeSubtree })
        .filter(
          (animation) =>
            animation.playState === "running" &&
            animation.effect?.getComputedTiming().iterations !==
              Number.POSITIVE_INFINITY,
        );
      if (running.length === 0) break;
      await Promise.allSettled(running.map((animation) => animation.finished));
    }
  }, subtree);
}

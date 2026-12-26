// Types for `test/gateMatchers.ts`. A declaration file, so the story browser
// project sees them for stories it imports without the preview.
import "vitest";
import "storybook/test";

declare module "vitest" {
  interface Assertion<R, T> {
    /** A gate: `aria-disabled`, no native `disabled`, and `data-tip` when a reason is given. */
    toBeGated(reason?: unknown): R;
  }
}

declare module "storybook/test" {
  interface Assertion<T> {
    toBeGated(reason?: unknown): Promise<void>;
  }
}

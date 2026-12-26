import { toBeEnabled } from "@testing-library/jest-dom/matchers";

type State = {
  isNot: boolean;
  equals: (a: unknown, b: unknown) => boolean;
};
type JestDomState = ThisParameterType<typeof toBeEnabled>;

/** Matchers for gated controls, registered with Vitest's and Storybook's `expect`. */
export const gateMatchers = {
  toBeGated(this: State, element: Element, reason?: unknown) {
    const native = element.matches(":disabled");
    const aria = element.getAttribute("aria-disabled");
    const tip = element.getAttribute("data-tip");
    return {
      pass:
        !native &&
        aria === "true" &&
        (reason === undefined || this.equals(tip, reason)),
      message: () =>
        `expected the element ${this.isNot ? "not " : ""}to be gated: ` +
        `native disabled=${native}, aria-disabled=${aria}, data-tip=${tip}`,
    };
  },
  /** A gate has no native `disabled`, so jest-dom alone would call it enabled. */
  toBeEnabled(this: JestDomState, element: Element) {
    const gated = element.getAttribute("aria-disabled") === "true";
    const native = toBeEnabled.call(this, element);
    return {
      pass: !gated && native.pass,
      message: gated
        ? () => 'expected the element to be enabled: aria-disabled="true"'
        : native.message,
    };
  },
};

import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { type A11yRule, expectNoA11yViolations } from "./a11y";

setProjectAnnotations(preview);

// jsdom has no layout: every observed element counts as fully on screen.
vi.stubGlobal(
  "IntersectionObserver",
  class {
    callback: (
      entries: { isIntersecting: boolean; intersectionRatio: number }[],
    ) => void;
    constructor(callback: typeof this.callback) {
      this.callback = callback;
    }
    observe() {
      this.callback([{ isIntersecting: true, intersectionRatio: 1 }]);
    }
    disconnect() {}
  },
);

const modules = import.meta.glob(
  ["../**/*.stories.ts", "../**/*.stories.tsx"],
  {
    eager: true,
  },
);
const stories = Object.entries(modules).flatMap(([path, module]) =>
  Object.entries(
    composeStories(module as Parameters<typeof composeStories>[0]),
  ).map(([name, Story]) => ({
    path,
    name,
    Story: Story as {
      run: (options: { canvasElement: HTMLElement }) => Promise<void>;
      parameters: { a11y?: { config?: { rules?: A11yRule[] } } };
    },
  })),
);

const STORY_TIMEOUT_MS = 20_000;

/** How many tipped elements the sweep saw, so a selector that stops matching cannot pass quietly. */
let tipsSeen = 0;

/** Catches a `title` that arrives through a built object, which the source scan cannot see. */
function expectNoNativeTips() {
  expect(
    [...document.querySelectorAll("[title]:not(iframe), svg title")].map(
      (element) => element.outerHTML.slice(0, 120),
    ),
  ).toEqual([]);
  for (const tipped of document.querySelectorAll("[data-tip]")) {
    tipsSeen += 1;
    for (const id of tipped.getAttribute("aria-describedby")?.split(/\s+/) ??
      []) {
      expect(document.getElementById(id), `describedby ${id}`).not.toBeNull();
    }
  }
}

const pointerMarkerStories = new Map([
  ["../system/MarkerLane.stories.tsx", ["Selecting", "Moving", "ReadOnly"]],
  ["../timeline/MarkerLaneHost.stories.tsx", ["AllMarkers"]],
]);

describe("all Storybook stories", () => {
  it("discovers colocated stories", () => {
    expect(stories.length).toBeGreaterThan(0);
  });

  it.each(stories)(
    "$path: $name renders, plays, and passes axe",
    async ({ path, name, Story }) => {
      const canvasElement = document.body.appendChild(
        document.createElement("div"),
      );
      try {
        if (pointerMarkerStories.get(path)?.includes(name)) {
          // jsdom gives mouse focus the same :focus-visible state as Tab.
          canvasElement.addEventListener(
            "mousedown",
            ({ target }) => {
              const marker =
                target instanceof Element
                  ? target.closest(".sys-marker-hit")
                  : null;
              if (!marker) return;
              const matches = marker.matches.bind(marker);
              const pointerFocus = vi
                .spyOn(marker, "matches")
                .mockImplementation(
                  (selector) =>
                    selector !== ":focus-visible" && matches(selector),
                );
              queueMicrotask(() => pointerFocus.mockRestore());
            },
            { capture: true, once: true },
          );
        }
        await Story.run({ canvasElement });
        if (!canvasElement.querySelector("main")) {
          canvasElement.setAttribute("role", "main");
        }
        // Some stories render overlays into document.body via React portals.
        await expectNoA11yViolations(
          document.body,
          Story.parameters.a11y?.config?.rules,
        );
        expectNoNativeTips();
      } finally {
        canvasElement.remove();
      }
    },
    STORY_TIMEOUT_MS,
  );

  it("saw tips to check", () => {
    expect(tipsSeen).toBeGreaterThan(0);
  });
});

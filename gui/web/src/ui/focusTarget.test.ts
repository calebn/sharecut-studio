import { afterEach, describe, expect, it, vi } from "vitest";
import { isValidFocusTarget, releasePointerFocus } from "./focusTarget";

describe("effective focus target visibility", () => {
  const nodes: HTMLElement[] = [];
  afterEach(() => {
    for (const node of nodes.splice(0)) node.remove();
  });
  function nestedTarget() {
    const ancestor = document.createElement("div");
    const parent = document.createElement("div");
    const target = document.createElement("button");
    ancestor.append(parent);
    parent.append(target);
    document.body.append(ancestor);
    nodes.push(ancestor);
    return { ancestor, target };
  }

  it("rejects a connected target below a CSS display none ancestor", () => {
    const { ancestor, target } = nestedTarget();
    expect(isValidFocusTarget(target)).toBe(true);
    ancestor.style.display = "none";
    expect(isValidFocusTarget(target)).toBe(false);
  });

  it("preserves a visible child overriding inherited ancestor visibility", () => {
    const { ancestor, target } = nestedTarget();
    ancestor.style.visibility = "hidden";
    expect(isValidFocusTarget(target)).toBe(false);
    target.style.visibility = "visible";
    expect(isValidFocusTarget(target)).toBe(true);
  });
});

describe("releasePointerFocus", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("lets pointer focus go though the gate clears before the next frame", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (run: FrameRequestCallback) =>
      frames.push(run),
    );
    const stop = releasePointerFocus();
    const button = document.body.appendChild(document.createElement("button"));
    const matches = button.matches.bind(button);
    vi.spyOn(button, "matches").mockImplementation(
      (selector) => selector !== ":focus-visible" && matches(selector),
    );
    button.focus();

    button.setAttribute("aria-disabled", "true");
    await Promise.resolve();
    button.removeAttribute("aria-disabled");
    await Promise.resolve();
    for (const run of frames) run(0);

    expect(document.activeElement).toBe(document.body);
    stop();
    button.remove();
  });

  it("leaves pointer focus on a button that is busy, not gated", async () => {
    const frames: FrameRequestCallback[] = [];
    vi.stubGlobal("requestAnimationFrame", (run: FrameRequestCallback) =>
      frames.push(run),
    );
    const stop = releasePointerFocus();
    const button = document.body.appendChild(document.createElement("button"));
    const matches = button.matches.bind(button);
    vi.spyOn(button, "matches").mockImplementation(
      (selector) => selector !== ":focus-visible" && matches(selector),
    );
    button.focus();

    button.setAttribute("aria-busy", "true");
    button.setAttribute("aria-disabled", "true");
    await Promise.resolve();
    for (const run of frames) run(0);

    expect(document.activeElement).toBe(button);
    stop();
    button.remove();
  });
});

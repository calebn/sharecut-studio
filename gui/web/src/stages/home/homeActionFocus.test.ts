import { afterEach, describe, expect, it, vi } from "vitest";
import { revealHomeAction } from "./homeActionFocus";

function fixture(top: number, bottom: number, barTop?: number) {
  const home = document.createElement("div");
  const target = document.createElement("button");
  target.textContent = "Action";
  target.style.outline = "2px solid black";
  target.style.outlineOffset = "3px";
  home.append(target);
  if (barTop !== undefined) {
    const bar = document.createElement("div");
    bar.className = "sys-home-bar";
    vi.spyOn(bar, "getBoundingClientRect").mockReturnValue(
      new DOMRect(0, barTop, 320, 568 - barTop),
    );
    home.append(bar);
  }
  document.body.append(home);
  vi.spyOn(target, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, top, 100, bottom - top),
  );
  vi.spyOn(window, "innerHeight", "get").mockReturnValue(568);
  const scroll = vi.spyOn(window, "scrollBy").mockImplementation(() => {});
  target.focus();
  return { home, target, scroll };
}

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
});

describe("Home action focus", () => {
  it("reveals a focused action above the viewport", () => {
    const { home, target, scroll } = fixture(-202, -58);
    revealHomeAction(home, target);
    expect(scroll).toHaveBeenCalledWith({ top: -207, behavior: "instant" });
  });

  it("reveals a focused action above the sticky Home bar", () => {
    const { home, target, scroll } = fixture(543, 639, 375);
    revealHomeAction(home, target);
    expect(scroll).toHaveBeenCalledWith({ top: 269, behavior: "instant" });
  });

  it("does not scroll an action that is already visible", () => {
    const { home, target, scroll } = fixture(120, 216, 375);
    revealHomeAction(home, target);
    expect(scroll).not.toHaveBeenCalled();
  });

  it("does not reveal a target after the person moved focus", () => {
    const { home, target, scroll } = fixture(-202, -58);
    const other = document.createElement("button");
    document.body.append(other);
    other.focus();
    revealHomeAction(home, target);
    expect(other).toHaveFocus();
    expect(scroll).not.toHaveBeenCalled();
  });
});

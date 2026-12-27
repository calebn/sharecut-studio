import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { pressOncePerHold } from "./pressOnce";

/** Whether the browser would still act on the key. */
const acts = (control: Element, key: string, repeat: boolean) =>
  fireEvent.keyDown(control, { key, repeat });

describe("holding Enter", () => {
  let stop: () => void;
  beforeEach(() => {
    stop = pressOncePerHold();
  });
  afterEach(() => stop());

  it.each([
    ["button", <button type="button" key="b" data-testid="it" />],
    [
      "link",
      <a key="a" href="#there" data-testid="it">
        There
      </a>,
    ],
    ["summary", <summary key="s" data-testid="it" />],
  ])("presses a %s once", (_, control) => {
    // A menu that keeps its keys to itself.
    render(
      <div
        role="menu"
        tabIndex={-1}
        onKeyDown={(event) => event.stopPropagation()}
      >
        {control}
      </div>,
    );
    const it = screen.getByTestId("it");
    expect(acts(it, "Enter", false)).toBe(true);
    expect(acts(it, "Enter", true)).toBe(false);
    expect(acts(it, "ArrowDown", true)).toBe(true);
  });

  it("keeps adding lines in a text field", () => {
    render(<textarea data-testid="it" />);
    expect(acts(screen.getByTestId("it"), "Enter", true)).toBe(true);
  });

  it("stops when it is taken off", () => {
    render(<button type="button" data-testid="it" />);
    stop();
    expect(acts(screen.getByTestId("it"), "Enter", true)).toBe(true);
  });
});

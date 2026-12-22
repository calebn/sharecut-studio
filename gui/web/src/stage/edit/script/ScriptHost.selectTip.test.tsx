import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import { seedScript } from "../../../test/scriptHostKit";
import { _resetCoachTipsForTests } from "../../../utils/coachTip";
import { ScriptHost } from "./ScriptHost";

const TIP = "Touch and hold a word to select it";

beforeEach(() => {
  localStorage.clear();
  _resetCoachTipsForTests();
  seedScript();
  useDawStore.setState({ pointerKind: "coarse", shellBreakpoint: "phone" });
});

describe("ScriptHost touch-and-hold tip", () => {
  it("teaches the first selection gesture on a phone Script, then goes on the next press and stays gone", () => {
    const first = render(<ScriptHost />);
    expect(screen.getByRole("note")).toHaveTextContent(TIP);
    act(() => {
      fireEvent.pointerDown(document.body);
    });
    expect(screen.queryByRole("note")).toBeNull();
    first.unmount();
    _resetCoachTipsForTests();
    render(<ScriptHost />);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it.each([
    ["a view-only share", { projectPath: "share:abc" }],
    ["a frozen review", { frozenReview: true }],
  ])("says nothing on %s, where nothing can be selected", (_name, state) => {
    useDawStore.setState({ shareCapabilities: ["view"], ...state });
    render(<ScriptHost />);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("says nothing with a mouse", () => {
    useDawStore.setState({ pointerKind: "fine" });
    render(<ScriptHost />);
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("says nothing off the phone, where text selects with a drag or a click", () => {
    useDawStore.setState({ shellBreakpoint: "desktop" });
    render(<ScriptHost />);
    expect(screen.queryByRole("note")).toBeNull();
  });
});

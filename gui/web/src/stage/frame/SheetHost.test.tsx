import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import type { StageSheet } from "../../types/stage";
import { ShareFlowProvider } from "../hosts/shareFlow";
import { SheetHost } from "./SheetHost";

const CONTENT = { tools: <button type="button">Inspect</button>, mix: <div /> };

const slider = () => screen.getByRole("slider", { name: "Sheet height" });
const height = () => slider().getAttribute("aria-valuetext");

function open(sheet: StageSheet | null) {
  act(() => useDawStore.getState().setOpenSheet(sheet));
}

function mount(folded: boolean) {
  const host = (next: boolean) => (
    <ShareFlowProvider>
      <SheetHost content={CONTENT} folded={next} />
    </ShareFlowProvider>
  );
  const view = render(host(folded));
  return (next: boolean) => view.rerender(host(next));
}

beforeEach(() => {
  useDawStore.setState({ shellBreakpoint: "phone", openSheet: null });
});

afterEach(cleanup);

describe("SheetHost detent on a folded frame", () => {
  it("opens Tools full", () => {
    mount(true);
    open("tools");
    expect(height()).toBe("Full height");
  });

  it("opens Tools at half when the frame is not folded", () => {
    mount(false);
    open("tools");
    expect(height()).toBe("Half height");
  });

  it("keeps the person's pick through a fold change", () => {
    const setFolded = mount(true);
    open("tools");
    fireEvent.change(slider(), { target: { value: "1" } });
    expect(height()).toBe("Half height");
    setFolded(false);
    expect(height()).toBe("Half height");
    setFolded(true);
    expect(height()).toBe("Half height");
  });

  it("follows the fold while the person has not picked", () => {
    const setFolded = mount(false);
    open("tools");
    expect(height()).toBe("Half height");
    setFolded(true);
    expect(height()).toBe("Full height");
  });

  it("opens Tools full again after the sheet closes", () => {
    mount(true);
    open("tools");
    fireEvent.change(slider(), { target: { value: "1" } });
    open(null);
    open("tools");
    expect(height()).toBe("Full height");
  });

  it.each(["history", "mix", "invite"] as const)(
    "keeps %s at half",
    (sheet) => {
      mount(true);
      open(sheet);
      expect(height()).toBe("Half height");
    },
  );

  it("opens Mix from untouched Tools at half", () => {
    mount(true);
    open("tools");
    expect(height()).toBe("Full height");
    open("mix");
    expect(height()).toBe("Half height");
  });

  it("shares a height picked in Tools with the next sheet and still opens Tools full", () => {
    mount(true);
    open("tools");
    fireEvent.change(slider(), { target: { value: "0" } });
    open("mix");
    expect(height()).toBe("Strip");
    fireEvent.change(slider(), { target: { value: "1" } });
    open("tools");
    expect(height()).toBe("Full height");
    fireEvent.change(slider(), { target: { value: "0" } });
    open("history");
    expect(height()).toBe("Strip");
    open("tools");
    expect(height()).toBe("Full height");
  });

  it("carries the shared detent between sheets when not folded", () => {
    mount(false);
    open("mix");
    fireEvent.change(slider(), { target: { value: "2" } });
    expect(height()).toBe("Full height");
    open(null);
    open("tools");
    expect(height()).toBe("Full height");
  });

  it("shows a dialog with no height slider on a tablet", () => {
    useDawStore.setState({ shellBreakpoint: "tablet" });
    mount(true);
    open("tools");
    expect(screen.getByRole("dialog", { name: "Tools" })).toBeTruthy();
    expect(screen.queryByRole("slider", { name: "Sheet height" })).toBeNull();
  });
});

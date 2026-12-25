import { screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { describedBy } from "./tipStore";

const idOf = (text: string) => describedBy(text)["aria-describedby"];
const said = (id: string | undefined) =>
  document.getElementById(id ?? "")?.getAttribute("alt");
const box = () => document.querySelector("[data-tip-store]");

describe("describedBy", () => {
  it("gives one id per text, resolving right after the call", () => {
    const undo = idOf("Undo (Ctrl+Z)");
    expect(said(undo)).toBe("Undo (Ctrl+Z)");
    expect(idOf("Undo (Ctrl+Z)")).toBe(undo);
    expect(idOf("Redo")).not.toBe(undo);
  });

  it("gives nothing for blank text", () => {
    expect(describedBy("  ")).toEqual({});
  });

  it("keeps its text outside the body, hidden from text queries", () => {
    const id = idOf("Zoom to fit");
    document.body.replaceChildren();
    expect(said(id)).toBe("Zoom to fit");
    expect(screen.queryByText("Zoom to fit")).toBeNull();
  });

  it("brings a detached box back with its old ids", () => {
    const first = idOf("Split at playhead");
    box()!.remove();
    const second = idOf("Ripple delete");
    expect(second).not.toBe(first);
    expect(said(first)).toBe("Split at playhead");
    expect(said(second)).toBe("Ripple delete");
  });

  it("does not reuse an id after the module is loaded again", async () => {
    const before = idOf("Mute");
    vi.resetModules();
    const fresh = await import("./tipStore");
    const after = fresh.describedBy("Solo")["aria-describedby"];
    expect(after).not.toBe(before);
    expect(said(before)).toBe("Mute");
    expect(said(after)).toBe("Solo");
    expect(document.querySelectorAll("[data-tip-store]")).toHaveLength(1);
  });

  it("takes text cut in the middle of an emoji", () => {
    const half = "Great 🎙".slice(0, -1);
    expect(said(idOf(half))).toBe(half);
  });
});

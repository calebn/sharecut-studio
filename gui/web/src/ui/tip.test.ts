import { render, screen } from "@testing-library/react";
import { createElement } from "react";
import { describe, expect, it } from "vitest";
import { readTip, TIP_AREA, tip, tipOwner } from "./tip";

const saidBy = (id: string | undefined) =>
  document.getElementById(id ?? "")?.getAttribute("alt");

function element(html: string): Element {
  const host = document.createElement("div");
  host.innerHTML = html;
  return host.firstElementChild as Element;
}

describe("tip", () => {
  it("draws a string and gives it to assistive tech as the description", () => {
    const attrs = tip("Undo (Ctrl+Z)");
    expect(attrs).toEqual({
      "data-tip": "Undo (Ctrl+Z)",
      "aria-describedby": expect.any(String),
    });
    expect(saidBy(attrs["aria-describedby"])).toBe("Undo (Ctrl+Z)");
    render(createElement("button", { type: "button", ...attrs }, "Undo"));
    expect(
      screen.getByRole("button", { name: "Undo" }),
    ).toHaveAccessibleDescription("Undo (Ctrl+Z)");
  });

  it("keeps the caller's description id, whatever the tip is", () => {
    const own = { "aria-describedby": "status" };
    expect(tip("Offline", own)).toEqual({
      "data-tip": "Offline",
      "aria-describedby": "status",
    });
    expect(tip({ text: "Cut", drawnOnly: true }, own)).toEqual({
      "data-tip": "Cut",
      "aria-describedby": "status",
    });
    expect(tip("  ", own)).toEqual(own);
    expect(tip(undefined, own)).toEqual(own);
  });

  it("describes a control whose own id is undefined", () => {
    const attrs = tip("Redo", { "aria-describedby": undefined });
    expect(saidBy(attrs["aria-describedby"])).toBe("Redo");
  });

  it("only draws what the name or another description already says", () => {
    expect(
      tip({ text: "Cut", detail: "2.4 s", side: "above", drawnOnly: true }),
    ).toEqual({
      "data-tip": "Cut",
      "data-tip-detail": "2.4 s",
      "data-tip-side": "above",
    });
  });

  it("writes nothing for a blank or missing tip, and no blank detail", () => {
    expect(tip(undefined)).toEqual({});
    expect(tip(null)).toEqual({});
    expect(tip("  ")).toEqual({});
    expect(tip({ text: "a", detail: " ", drawnOnly: true })).toEqual({
      "data-tip": "a",
    });
  });
});

describe("readTip and tipOwner", () => {
  it("reads an element's own tip", () => {
    const button = element(
      '<button data-tip="Maya" data-tip-detail="Stale" data-tip-side="beside"></button>',
    );
    expect(readTip(button)).toEqual({
      text: "Maya",
      detail: "Stale",
      side: "beside",
    });
    expect(readTip(element("<button></button>"))).toBeNull();
    expect(readTip(element('<button data-tip=" "></button>'))).toBeNull();
  });

  it("inherits from the nearest tipped ancestor, as title does", () => {
    const button = element('<button data-tip="a"><span></span></button>');
    expect(tipOwner(button.firstElementChild as Element)).toBe(button);
    expect(tipOwner(element("<span></span>"))).toBeNull();
  });

  it("an area counts as the tipped control inside it, or as nothing without one", () => {
    const attr = Object.keys(TIP_AREA)[0];
    const area = element(
      `<span ${attr}><button data-tip="a"></button><i></i></span>`,
    );
    expect(tipOwner(area.querySelector("i") as Element)).toBe(
      area.querySelector("button"),
    );
    const empty = element(`<span ${attr}><i></i></span>`);
    expect(tipOwner(empty.querySelector("i") as Element)).toBeNull();
  });
});

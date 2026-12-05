import { describe, expect, it, vi } from "vitest";
import { timelineCorner } from "./timelineCorner";

const selector = ":scope > .edit-timeline-col > .edit-corner";
function rootWith(markup: string) {
  const root = document.createElement("div");
  root.innerHTML = markup;
  return root;
}

describe("timeline corner lookup", () => {
  it("does not scan a timeline subtree to find its direct corner", () => {
    const root = rootWith(`
      <div><div class="edit-timeline-col"><div class="edit-corner"></div></div></div>
      <div class="edit-timeline-col">
        <div><div class="edit-corner"></div></div>
        <div class="timeline-area"></div>
        <div class="edit-corner" id="first"></div>
      </div>
      <div class="edit-timeline-col"><div class="edit-corner" id="second"></div></div>
    `);
    const expected = root.querySelector(selector);
    expect(expected?.id).toBe("first");
    const query = vi.spyOn(root, "querySelector");
    expect(timelineCorner(root)).toBe(expected);
    expect(query).not.toHaveBeenCalled();
  });

  it("preserves tree order, skips columns without a corner, and sees DOM replacements", () => {
    const root = rootWith(`
      <div class="edit-timeline-col"><span><div class="edit-corner"></div></span></div>
      <div class="edit-timeline-col"><div class="edit-corner" id="first"></div></div>
      <div class="edit-timeline-col"><div class="edit-corner" id="second"></div></div>
    `);
    expect(timelineCorner(root)).toBe(root.querySelector(selector));
    expect(timelineCorner(root)?.id).toBe("first");
    root.querySelector("#first")?.remove();
    expect(timelineCorner(root)?.id).toBe("second");
    const column = root.firstElementChild!;
    const replacement = document.createElement("div");
    replacement.className = "edit-corner";
    column.append(replacement);
    expect(timelineCorner(root)).toBe(replacement);
    root.replaceChildren();
    expect(timelineCorner(root)).toBeNull();
    const nextRoot = rootWith(
      '<div class="edit-timeline-col"><div class="edit-corner" id="new"></div></div>',
    );
    expect(timelineCorner(nextRoot)?.id).toBe("new");
    expect(timelineCorner(root)).toBeNull();
  });

  it("retains native selector semantics for non-Element ParentNode roots", () => {
    const fragment = document.createDocumentFragment();
    fragment.append(
      ...Array.from(
        rootWith(
          '<div class="edit-timeline-col"><div class="edit-corner"></div></div>',
        ).children,
      ),
    );
    const doc = document.implementation.createHTMLDocument();
    doc.documentElement.className = "edit-timeline-col";
    doc.body.className = "edit-corner";
    expect(timelineCorner(fragment)).toBe(fragment.querySelector(selector));
    expect(timelineCorner(doc)).toBe(doc.querySelector(selector));
    expect(timelineCorner(null)).toBeNull();
    expect(timelineCorner(undefined)).toBeNull();
  });
});

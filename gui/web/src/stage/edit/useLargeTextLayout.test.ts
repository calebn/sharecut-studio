import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
  applyLargeTextLayout,
  cornerCoversLane,
  roomUnderLanes,
  useLargeTextLayout,
} from "./useLargeTextLayout";

function box(top: number, bottom: number, left = 0, right = 100): DOMRect {
  return { top, bottom, left, right, height: bottom - top } as DOMRect;
}

function workspace(corner: DOMRect | null, lanes: DOMRect[]): HTMLElement {
  const root = document.createElement("div");
  if (corner) {
    const el = document.createElement("div");
    el.className = "edit-corner";
    el.getBoundingClientRect = () => corner;
    root.append(el);
  }
  for (const rect of lanes) {
    const lane = document.createElement("div");
    lane.dataset.testid = "timeline-lane";
    lane.getBoundingClientRect = () => rect;
    root.append(lane);
  }
  return root;
}

describe("cornerCoversLane", () => {
  afterEach(() => {
    document.body.replaceChildren();
  });

  it("is true when the corner overlaps any lane", () => {
    expect(
      cornerCoversLane(workspace(box(80, 120), [box(0, 100), box(100, 200)])),
    ).toBe(true);
  });

  it("is false when the corner sits under the last lane", () => {
    expect(
      cornerCoversLane(workspace(box(210, 260), [box(0, 100), box(100, 200)])),
    ).toBe(false);
  });

  it("is false beside a lane the corner does not reach horizontally", () => {
    expect(
      cornerCoversLane(workspace(box(80, 120, 150, 250), [box(0, 100)])),
    ).toBe(false);
  });

  it("is false when there is no corner", () => {
    expect(cornerCoversLane(workspace(null, [box(0, 100)]))).toBe(false);
  });
});

function rootSize(px: number | null) {
  document.documentElement.style.fontSize = px === null ? "" : `${px}px`;
}

describe("applyLargeTextLayout", () => {
  afterEach(() => {
    rootSize(null);
    document.body.replaceChildren();
  });

  it("marks a 24 px root as large and keeps the corner floating while it covers nothing", () => {
    rootSize(24);
    const root = workspace(box(210, 260), [box(0, 100), box(100, 200)]);
    applyLargeTextLayout(root);
    expect(root.dataset.text).toBe("large");
    expect(root.dataset.corner).toBeUndefined();
  });

  it("moves the corner below the lanes while it covers one", () => {
    rootSize(32);
    const root = workspace(box(80, 120), [box(0, 100)]);
    applyLargeTextLayout(root);
    expect(root.dataset.corner).toBe("below");
  });

  it("keeps the corner below until a corner's height of room opens under the lanes", () => {
    rootSize(32);
    const tight = workspace(box(120, 160), [box(0, 100)]);
    tight.dataset.corner = "below";
    applyLargeTextLayout(tight);
    expect(tight.dataset.corner).toBe("below");
    const roomy = workspace(box(150, 190), [box(0, 100)]);
    roomy.dataset.corner = "below";
    applyLargeTextLayout(roomy);
    expect(roomy.dataset.corner).toBeUndefined();
  });

  it("drops data-text and data-corner when the root shrinks below 24 px", () => {
    rootSize(32);
    const root = workspace(box(80, 120), [box(0, 100)]);
    applyLargeTextLayout(root);
    expect(root.dataset.corner).toBe("below");
    rootSize(16);
    applyLargeTextLayout(root);
    expect(root.dataset.text).toBeUndefined();
    expect(root.dataset.corner).toBeUndefined();
  });
});

describe("roomUnderLanes", () => {
  it("needs a corner and a lane", () => {
    expect(roomUnderLanes(workspace(null, [box(0, 100)]))).toBe(false);
    expect(roomUnderLanes(workspace(box(200, 240), []))).toBe(false);
  });
});

describe("useLargeTextLayout", () => {
  afterEach(() => {
    document.body.replaceChildren();
  });

  it("hangs a one-rem probe on the workspace, so a root size change is observed, and removes it on unmount", () => {
    const root = document.createElement("div");
    document.body.append(root);
    const { unmount } = renderHook(() => useLargeTextLayout(root));
    expect(root.querySelectorAll('[aria-hidden="true"]')).toHaveLength(1);
    unmount();
    expect(root.querySelectorAll('[aria-hidden="true"]')).toHaveLength(0);
  });
});

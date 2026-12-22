import { renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { rememberPressedControl } from "../ui/pressedControl";
import {
  restTopWithDock,
  sheetToastClearancePx,
  toastDockBottomPx,
  useToastDock,
} from "./toastDock";

/** 390×844 phone: transport 0–52, mode nav 792–844, toast 62 tall, 12px gap. */
const phone = {
  viewportHeight: 844,
  ceilingPx: 52,
  restTopPx: 792,
  toastHeightPx: 62,
  gapPx: 12,
};

describe("toastDockBottomPx (phone)", () => {
  it("sits just above the mode nav when nothing else is docked", () => {
    expect(toastDockBottomPx({ ...phone, floorTopsPx: [792] })).toBe(
      844 - 792 + 12,
    );
  });

  it("sits above a docked bar instead of covering it", () => {
    expect(toastDockBottomPx({ ...phone, floorTopsPx: [792, 732] })).toBe(
      844 - 732 + 12,
    );
  });

  it("sits above a half sheet, over the timeline, under the transport", () => {
    const bottom = toastDockBottomPx({
      ...phone,
      floorTopsPx: [792, 732, 396],
    });
    expect(bottom).toBe(844 - 396 + 12);
    const toastTop = 844 - bottom - phone.toastHeightPx;
    expect(toastTop).toBeGreaterThanOrEqual(phone.ceilingPx);
  });

  it("falls back above the mode nav when a full sheet leaves no free band", () => {
    expect(toastDockBottomPx({ ...phone, floorTopsPx: [792, 732, 0] })).toBe(
      844 - 792 + 12,
    );
  });

  it("falls back when the band above a tall sheet cannot fit the toast", () => {
    expect(toastDockBottomPx({ ...phone, floorTopsPx: [792, 100] })).toBe(
      844 - 792 + 12,
    );
  });

  it("moves above the control just pressed when the full-sheet spot covers it", () => {
    // Full sheet: the fallback spot is 718–780; "Move track down" is 730–774.
    const bottom = toastDockBottomPx({
      ...phone,
      floorTopsPx: [792, 0],
      pressedPx: { top: 730, bottom: 774 },
    });
    expect(bottom).toBe(844 - 730 + 12);
    expect(844 - bottom).toBeLessThanOrEqual(730);
  });

  it("slides into the gap over the chrome when the control only reaches into the spot's top", () => {
    // Deliver at 320x568, root 32: the spot is 375–507 and Copy link is 291–379.
    const bottom = toastDockBottomPx({
      viewportHeight: 568,
      ceilingPx: 97,
      floorTopsPx: [523],
      restTopPx: 523,
      toastHeightPx: 132,
      gapPx: 16,
      pressedPx: { top: 291, bottom: 379 },
    });
    expect(bottom).toBe(568 - (379 + 132));
  });

  it("clears the pinned Export button as well as the control just pressed", () => {
    // Deliver at 320x568, root 16: Copy link is 250-294, the pinned Export 392-440.
    expect(
      toastDockBottomPx({
        viewportHeight: 568,
        ceilingPx: 45,
        floorTopsPx: [456],
        restTopPx: 512,
        toastHeightPx: 90,
        gapPx: 8,
        pressedPx: { top: 250, bottom: 294 },
        pinnedPx: [{ top: 392, bottom: 440 }],
      }),
    ).toBe(568 - (392 - 8));
  });

  it("keeps clear of the pressed control when no spot above Export does", () => {
    // Deliver at 320x568, root 32: above Export (379) would cover Copy link (291-379).
    expect(
      toastDockBottomPx({
        viewportHeight: 568,
        ceilingPx: 97,
        floorTopsPx: [523],
        restTopPx: 523,
        toastHeightPx: 132,
        gapPx: 16,
        pressedPx: { top: 291, bottom: 379 },
        pinnedPx: [{ top: 395, bottom: 491 }],
      }),
    ).toBe(568 - (379 + 132));
  });

  it("moves below the control just pressed when there is no room above it", () => {
    // A tall status area (ceiling 280) over a sheet at 500: the spot is 426–488.
    const bottom = toastDockBottomPx({
      ...phone,
      ceilingPx: 280,
      floorTopsPx: [792, 500],
      pressedPx: { top: 290, bottom: 440 },
    });
    expect(bottom).toBe(844 - (440 + 12 + 62));
  });

  it("keeps its spot when the control just pressed is clear of it", () => {
    expect(
      toastDockBottomPx({
        ...phone,
        floorTopsPx: [792, 0],
        pressedPx: { top: 300, bottom: 344 },
      }),
    ).toBe(844 - 792 + 12);
  });

  it("keeps its spot when a pressed control fills the whole band", () => {
    expect(
      toastDockBottomPx({
        ...phone,
        floorTopsPx: [792, 0],
        pressedPx: { top: 60, bottom: 780 },
      }),
    ).toBe(844 - 792 + 12);
  });
});

describe("toastDockBottomPx keeps the comment field and its name field clear (#2199)", () => {
  const landscape = {
    viewportHeight: 390,
    ceilingPx: 0,
    floorTopsPx: [],
    restTopPx: 362,
    toastHeightPx: 62,
    gapPx: 8,
  };
  const composer = { top: 306, bottom: 354 };

  it("rests above the status bar when no field is under it", () => {
    expect(toastDockBottomPx(landscape)).toBe(390 - 362 + 8);
  });

  it("moves above the composer when the resting spot would cover it", () => {
    const bottom = toastDockBottomPx({ ...landscape, protectPx: [composer] });
    expect(bottom).toBe(390 - (306 - 8));
  });

  it("moves below the composer when there is no room above it", () => {
    const bottom = toastDockBottomPx({
      ...landscape,
      protectPx: [{ top: 20, bottom: 300 }],
    });
    expect(bottom).toBe(390 - (300 + 8 + 62));
  });

  it("clears the composer even when that passes the ceiling", () => {
    const bottom = toastDockBottomPx({
      viewportHeight: 340,
      ceilingPx: 90,
      floorTopsPx: [288, 120],
      restTopPx: 288,
      toastHeightPx: 62,
      gapPx: 8,
      protectPx: [{ top: 120, bottom: 250 }],
    });
    expect(bottom).toBe(340 - (120 - 8));
  });

  it("keeps the resting spot when the field is clear of it", () => {
    expect(
      toastDockBottomPx({
        ...landscape,
        protectPx: [{ top: 100, bottom: 200 }],
      }),
    ).toBe(390 - 362 + 8);
  });

  it("passes the ceiling to clear a pressed control as well as the field", () => {
    expect(
      toastDockBottomPx({
        viewportHeight: 400,
        ceilingPx: 150,
        floorTopsPx: [],
        restTopPx: 380,
        toastHeightPx: 62,
        gapPx: 8,
        pressedPx: { top: 300, bottom: 370 },
        protectPx: [{ top: 200, bottom: 260 }],
      }),
    ).toBe(400 - (200 - 8));
  });

  it("relaxes other controls only after no position clears them with the protected field", () => {
    expect(
      toastDockBottomPx({
        viewportHeight: 400,
        ceilingPx: 150,
        floorTopsPx: [],
        restTopPx: 380,
        toastHeightPx: 62,
        gapPx: 8,
        pressedPx: { top: 0, bottom: 300 },
        protectPx: [{ top: 300, bottom: 380 }],
      }),
    ).toBe(400 - (300 - 8));
  });

  it("keeps the resting spot when no side of the field has room", () => {
    expect(
      toastDockBottomPx({
        ...landscape,
        protectPx: [{ top: 10, bottom: 380 }],
      }),
    ).toBe(390 - 362 + 8);
  });
});

describe("restTopWithDock", () => {
  it("rests on the dock top when the dock is higher than the chrome row", () => {
    expect(restTopWithDock(792, [686])).toBe(686);
    expect(restTopWithDock(792, [686, 700])).toBe(686);
  });

  it("keeps the chrome row without a dock", () => {
    expect(restTopWithDock(792, [])).toBe(792);
    expect(restTopWithDock(844, [])).toBe(844);
  });
});

describe("sheetToastClearancePx", () => {
  const scroll = { top: 122, bottom: 479, left: 0, right: 320 };
  const toast = { top: 268, bottom: 552, left: 32, right: 288 };

  it("makes room for the last sheet row above a bottom-overlapping toast", () => {
    expect(sheetToastClearancePx(scroll, toast, 88, 16)).toBe(227);
  });

  it("counts a toast that leaves less than a touch target below it", () => {
    expect(
      sheetToastClearancePx(scroll, { ...toast, bottom: 442 }, 88, 16),
    ).toBe(227);
  });

  it.each([
    ["below the body", { ...toast, top: 479, bottom: 552 }],
    ["above the tail", { ...toast, bottom: 400 }],
    ["beside the body", { ...toast, left: 320, right: 480 }],
    ["no room for a complete touch row", { ...toast, top: 210 }],
    ["covering the entire body", { ...toast, top: 100 }],
  ] as const)("does not add scroll space when %s", (_name, box) => {
    expect(sheetToastClearancePx(scroll, box, 88, 16)).toBe(0);
  });
});

describe("useToastDock", () => {
  const boxes: Element[] = [];
  afterEach(() => {
    for (const el of boxes.splice(0)) el.remove();
    delete document.documentElement.dataset.shell;
    rememberPressedControl(null);
    vi.restoreAllMocks();
  });

  function box(
    className: string,
    top: number,
    bottom: number,
    left = 0,
    right = 390,
  ): HTMLElement {
    const el = document.createElement("div");
    el.className = className;
    el.getBoundingClientRect = () =>
      ({
        top,
        bottom,
        left,
        right,
        width: right - left,
        height: bottom - top,
      }) as DOMRect;
    document.body.append(el);
    boxes.push(el);
    return el;
  }

  it("reserves the covered sheet scroll tail only while an app toast overlaps it", () => {
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(568);
    document.documentElement.dataset.shell = "phone";
    document.documentElement.style.fontSize = "32px";
    const { region, card } = mountRegion();
    card.getBoundingClientRect = () => new DOMRect(32, 0, 256, 284);
    box("stage-frame-tabs", 568, 568);
    const sheet = box("bottom-sheet bottom-sheet--full", 0, 479, 0, 320);
    const scroll = box("sys-sheet-scroll", 122, 479, 0, 320);
    const footer = box("sys-sheet-footer", 479, 568, 0, 320);
    sheet.append(scroll, footer);
    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    try {
      // At 200%, the toast rests at 268–552. To scroll a final row clear
      // of that bottom overlay requires the covered tail plus the gap.
      expect(scroll.style.getPropertyValue("--toast-sheet-clearance")).toBe(
        "7.09375rem",
      );
      expect(region.style.getPropertyValue("--toast-dock-bottom")).toBe(
        "0.5rem",
      );
      expect(footer.style.getPropertyValue("--toast-sheet-clearance")).toBe("");
      expect(sheet.style.getPropertyValue("--toast-sheet-clearance")).toBe("");
    } finally {
      unmount();
      document.documentElement.style.removeProperty("font-size");
    }
    expect(scroll.style.getPropertyValue("--toast-sheet-clearance")).toBe("");
  });

  it.each([
    ["tablet", "bottom-sheet--full", false],
    ["desktop", "bottom-sheet--full", false],
    ["phone", "bottom-sheet--column", false],
    ["phone", "bottom-sheet--panel-scroll", false],
    ["phone", "bottom-sheet--full", true],
  ] as const)(
    "does not add clearance on %s %s (covered: %s)",
    (shell, kind, covered) => {
      vi.spyOn(window, "innerHeight", "get").mockReturnValue(568);
      document.documentElement.dataset.shell = shell;
      document.documentElement.style.fontSize = "32px";
      const { region, card } = mountRegion();
      if (covered) region.setAttribute("inert", "");
      card.getBoundingClientRect = () => new DOMRect(32, 0, 256, 284);
      box("stage-frame-tabs", 568, 568);
      box("stage-frame-player", 568, 568);
      const sheet = box(`bottom-sheet ${kind}`, 0, 479, 0, 320);
      const scroll = box("sys-sheet-scroll", 122, 479, 0, 320);
      sheet.append(scroll);
      const { unmount } = renderHook(() =>
        useToastDock({ current: region }, true),
      );
      try {
        expect(scroll.style.getPropertyValue("--toast-sheet-clearance")).toBe(
          "",
        );
      } finally {
        unmount();
        document.documentElement.style.removeProperty("font-size");
      }
    },
  );

  it("docks above the phone Inspector sheet's grip, whose hit area rises above its edge", () => {
    document.documentElement.dataset.shell = "phone";
    const region = document.createElement("div");
    const card = document.createElement("div");
    card.getBoundingClientRect = () => new DOMRect(40, 0, 310, 62);
    region.append(card);
    document.body.append(region);
    boxes.push(region);
    box("stage-frame-tabs", 792, 844);
    box("stage-frame-player", 732, 792);
    const sheet = box("sys-inspector sys-inspector--phone", 400, 732);
    const grip = document.createElement("div");
    grip.className = "sys-inspector-grip";
    grip.getBoundingClientRect = () =>
      ({
        top: 372,
        bottom: 416,
        left: 173,
        right: 217,
        width: 44,
        height: 44,
      }) as DOMRect;
    sheet.append(grip);
    box("stage-frame-header", 0, 52);
    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    const bottom = Number.parseFloat(
      region.style.getPropertyValue("--toast-dock-bottom"),
    );
    unmount();
    expect(bottom * 16).toBe(window.innerHeight - 372 + 8);
  });

  it("docks above the Player so a toast leaves it free", () => {
    document.documentElement.dataset.shell = "phone";
    const region = document.createElement("div");
    const card = document.createElement("div");
    card.getBoundingClientRect = () => new DOMRect(40, 0, 310, 62);
    region.append(card);
    document.body.append(region);
    boxes.push(region);
    box("stage-frame-tabs", 792, 844);
    box("stage-frame-player", 690, 792);
    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    const bottom = Number.parseFloat(
      region.style.getPropertyValue("--toast-dock-bottom"),
    );
    unmount();
    expect(bottom * 16).toBe(window.innerHeight - 690 + 8);
  });

  it("clears the phone Edit dock and the Inspect grip above it", () => {
    document.documentElement.dataset.shell = "phone";
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", 792, 844);
    box("stage-frame-player", 738, 792);
    const dock = box("edit-dock", 682, 738);

    expect(readBottom()).toBe(window.innerHeight - 682 + 8);
    const grip = box("sys-actions-grip", 638, 686, 173, 217);
    dock.append(grip);
    expect(readBottom()).toBe(window.innerHeight - 638 + 8);
  });

  it("does not reserve a floor for an Edit dock hidden behind the Inspector", () => {
    document.documentElement.dataset.shell = "phone";
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", 792, 844);
    box("stage-frame-player", 738, 792);
    const dock = box("edit-dock", 682, 738);
    dock.style.visibility = "hidden";
    dock.append(box("sys-actions-grip", 638, 686, 173, 217));

    expect(readBottom()).toBe(window.innerHeight - 738 + 8);
    box("bottom-sheet bottom-sheet--half", 395, 738);
    expect(readBottom()).toBe(window.innerHeight - 395 + 8);
  });

  it("rests above the Room dock when a full sheet leaves no free band", () => {
    document.documentElement.dataset.shell = "phone";
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", 792, 844);
    box("sys-room-view-dock", 686, 792);
    box("stage-frame-header", 0, 52);
    box("bottom-sheet bottom-sheet--full", 52, 686);
    expect(readBottom()).toBe(window.innerHeight - 686 + 8);
  });

  it("docks above the Room dock when the sheet is closed", () => {
    document.documentElement.dataset.shell = "phone";
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", 792, 844);
    box("sys-room-view-dock", 686, 792);
    box("stage-frame-header", 0, 52);
    expect(readBottom()).toBe(window.innerHeight - 686 + 8);
  });

  it("rests above the timeline's corner buttons, on a desktop too", () => {
    const { readBottom } = mountRegion();
    box("stage-frame-player", 744, 800);
    const column = box("edit-timeline-col", 48, 744, 0, 880);
    column.append(box("edit-corner", 688, 736, 320, 872));

    expect(readBottom()).toBe(window.innerHeight - 688 + 8);
  });

  function mountRegion() {
    const region = document.createElement("div");
    const card = document.createElement("div");
    card.getBoundingClientRect = () => new DOMRect(40, 0, 310, 62);
    region.append(card);
    document.body.append(region);
    boxes.push(region);
    const readBottom = () => {
      const { unmount } = renderHook(() =>
        useToastDock({ current: region }, true),
      );
      const bottom = Number.parseFloat(
        region.style.getPropertyValue("--toast-dock-bottom"),
      );
      unmount();
      return bottom * 16;
    };
    return { readBottom, region, card };
  }

  it("moves above a comment field the resting spot would cover on a tablet (#2199)", () => {
    document.documentElement.dataset.shell = "tablet";
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-player", H - 28, H);
    box("sys-composer", H - 84, H - 36);
    expect(readBottom()).toBe(H - (H - 84) + 8);
  });

  it("moves above a pinned selection bar so its Show selection stays in reach", () => {
    document.documentElement.dataset.shell = "desktop";
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-player", H - 28, H);
    box(
      "sys-actions sys-actions--floating sys-actions--pinned",
      H - 76,
      H - 36,
    );
    expect(readBottom()).toBe(H - (H - 76) + 8);
  });

  it("ignores a comment field scrolled out of its panel (#2199)", () => {
    document.documentElement.dataset.shell = "tablet";
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-player", H - 28, H);
    const panel = box("panel", H - 200, H - 100);
    panel.style.overflowY = "auto";
    panel.append(box("sys-composer", H - 60, H - 10));
    expect(readBottom()).toBe(28 + 8);
  });

  it.each([
    ["disjoint", 1177, 1424, 36],
    ["overlapping", 600, 847, 900 - 588.78125 + 8],
    ["partially overlapping", 862, 1109, 900 - 588.78125 + 8],
    ["touching the right edge", 862.5, 1109.5, 36],
    ["touching the left edge", 330.5, 577.5, 36],
  ])(
    "keeps only %s side composers in the card's path",
    (_name, left, right, expected) => {
      vi.spyOn(window, "innerHeight", "get").mockReturnValue(900);
      document.documentElement.dataset.shell = "desktop";
      const { readBottom, card, region } = mountRegion();
      card.getBoundingClientRect = () => new DOMRect(577.5, 537, 285, 43.59375);
      region.getBoundingClientRect = () => new DOMRect(16, 537, 1408, 43.59375);
      box("stage-frame-player", 872, 900, 0, 1440);
      const inspector = box("inspector", 57, 871, 0, 1440);
      inspector.style.overflowY = "auto";
      inspector.append(box("sys-composer", 588.78125, 901.78125, left, right));
      expect(readBottom()).toBe(expected);
    },
  );

  it("ignores a disjoint protected composer", () => {
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-player", H - 28, H);
    box("sys-composer", H - 84, H - 36, 360, 390);
    expect(readBottom()).toBe(36);
  });

  it.each([
    ["shown", false, 84],
    ["inert behind a dialog", true, 12],
  ])("keeps clear of the Export button when %s", (_name, inert, expected) => {
    document.documentElement.dataset.shell = "phone";
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", H - 4, H);
    const foot = box("dv-foot", H - 76, H - 4);
    foot.toggleAttribute("inert", inert);
    foot.append(box("dv-export", H - 76, H - 28, 40, 390));
    expect(readBottom()).toBe(expected);
  });

  it("projects the pressed control against the card", () => {
    document.documentElement.dataset.shell = "phone";
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-tabs", H - 52, H);
    const control = box("", H - 110, H - 60, 360, 390);
    control.tabIndex = 0;
    rememberPressedControl(control);
    expect(readBottom()).toBe(60);
    control.getBoundingClientRect = () => new DOMRect(340, H - 110, 50, 50);
    expect(readBottom()).toBe(118);
  });

  it.each([
    ["horizontal", "hidden", "visible", 360, 390, 0, 768, 36],
    ["empty horizontal", "hidden", "visible", 380, 390, 0, 768, 36],
    ["empty vertical", "visible", "auto", 0, 390, 732, 768, 36],
    ["vertical", "visible", "auto", 0, 390, 0, 600, 36],
    ["partly horizontal", "auto", "visible", 340, 390, 0, 768, 92],
    ["partly vertical", "visible", "hidden", 0, 390, 700, 768, 76],
    ["both axes", "hidden", "auto", 340, 390, 700, 768, 76],
  ])(
    "clips protected fields on %s ancestors",
    (_name, overflowX, overflowY, left, right, top, bottom, expected) => {
      vi.spyOn(window, "innerHeight", "get").mockReturnValue(768);
      const { readBottom } = mountRegion();
      box("stage-frame-player", 740, 768);
      const panel = box("panel", top, bottom, left, right);
      panel.style.overflowX = overflowX;
      panel.style.overflowY = overflowY;
      panel.append(box("sys-composer", 684, 732, 300, 380));
      expect(readBottom()).toBe(expected);
    },
  );

  it.each([
    [0, 48],
    [80, 0],
  ])(
    "ignores a protected field with width %s and height %s",
    (width, height) => {
      const H = window.innerHeight;
      const { readBottom } = mountRegion();
      box("stage-frame-player", H - 28, H);
      box("sys-composer", H - 84, H - 84 + height, 40, 40 + width);
      expect(readBottom()).toBe(36);
    },
  );

  it("remeasures card width on the next frame without using its current vertical position", () => {
    const frames: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
      frames.push(callback);
      return frames.length;
    });
    const H = window.innerHeight;
    const { region, card } = mountRegion();
    box("stage-frame-player", H - 28, H);
    box("sys-composer", H - 84, H - 36, 360, 390);
    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    const bottom = () =>
      Number.parseFloat(region.style.getPropertyValue("--toast-dock-bottom")) *
      16;
    expect(bottom()).toBe(36);
    card.getBoundingClientRect = () => new DOMRect(40, -500, 340, 62);
    frames.shift()?.(0);
    expect(bottom()).toBe(92);
    card.getBoundingClientRect = () => new DOMRect(40, 2000, 310, 62);
    frames.shift()?.(1);
    expect(bottom()).toBe(36);
    unmount();
  });

  it("sets --toast-sheet-clearance on .sys-inspector--phone .sys-inspector-scroll when toast rests gapPx above scroll.bottom", () => {
    const frames: FrameRequestCallback[] = [];
    vi.spyOn(window, "requestAnimationFrame").mockImplementation((callback) => {
      frames.push(callback);
      return frames.length;
    });
    document.documentElement.dataset.shell = "phone";
    vi.spyOn(window, "innerHeight", "get").mockReturnValue(844);
    const { region } = mountRegion();
    box("stage-frame-tabs", 792, 844);
    const inspector = document.createElement("div");
    inspector.className = "sys-inspector sys-inspector--phone";
    const scroll = document.createElement("div");
    scroll.className = "sys-inspector-scroll";
    scroll.getBoundingClientRect = () => new DOMRect(0, 120, 390, 672);
    inspector.append(scroll);
    document.body.append(inspector);
    const { unmount } = renderHook(() =>
      useToastDock({ current: region }, true),
    );
    const clearance = parseFloat(
      scroll.style.getPropertyValue("--toast-sheet-clearance"),
    );
    expect(clearance).toBeGreaterThan(0);
    expect(
      sheetToastClearancePx(
        { top: 120, bottom: 792, left: 0, right: 390 },
        { top: 718, bottom: 780, left: 40, right: 350 },
        44,
        12,
      ),
    ).toBe(792 - 718 + 12);
    unmount();
  });

  it("protects a desktop inspector inline refusal row when horizontally overlapped", () => {
    const H = window.innerHeight;
    const { readBottom } = mountRegion();
    box("stage-frame-player", H - 28, H);
    const card = document.createElement("div");
    card.className = "sys-inspector sys-inspector--card";
    const row = document.createElement("div");
    row.dataset.row = "refused";
    row.getBoundingClientRect = () => new DOMRect(120, H - 90, 200, 36);
    card.append(row);
    document.body.append(card);
    expect(readBottom()).toBe(98);
  });
});

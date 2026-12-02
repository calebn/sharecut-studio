import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { RoomView } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";
import { UnreadStore } from "./useUnreadNotes";

/**
 * #4660: Safari's post-rotation pan moves the stage frame down by
 * `--viewport-pan-top`; the host Room's Comments sheet must still start at the
 * room header's foot. The pan needs `pointer: coarse`, so this file runs in the
 * touch instance of vitest.stories.config.ts (hasTouch), apart from the rest.
 */

const FRAME_HEADER = 44;
let frameEl: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  frameEl?.remove();
  root = undefined;
  frameEl = undefined;
  const html = document.documentElement;
  html.style.fontSize = "";
  html.style.removeProperty("--frame-header-end");
  html.style.removeProperty("--viewport-pan-top");
  html.removeAttribute("data-viewport-pan");
  html.removeAttribute("data-shell");
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
const noop = () => {};
const rect = (el: Element) => el.getBoundingClientRect();

const ME: RoomPerson = {
  role: "host",
  person: { name: "Maya", colorIndex: 1 },
  you: true,
  presence: "live",
  connection: "good",
  level: 0.4,
};
const GUEST: RoomPerson = {
  role: "guest",
  person: { name: "Ava", colorIndex: 0 },
  presence: "live",
  connection: "good",
  level: 0.2,
};

function setPan(pan: number) {
  const html = document.documentElement;
  if (pan > 0) {
    html.setAttribute("data-viewport-pan", "on");
    html.style.setProperty("--viewport-pan-top", `${pan}px`);
  } else {
    html.removeAttribute("data-viewport-pan");
    html.style.removeProperty("--viewport-pan-top");
  }
}

/** The embedded host's room in a fixed frame placed as stage-frame.css places it under a pan. */
async function openCommentsSheet(width: number, height: number) {
  await page.viewport(width, height);
  const html = document.documentElement;
  html.setAttribute("data-shell", "phone");
  html.style.setProperty("--frame-header-end", `${FRAME_HEADER}px`);
  frameEl = document.createElement("div");
  frameEl.style.cssText =
    "position:fixed;inset-inline:0;inset-block:var(--viewport-pan-top,0px) auto;block-size:100%;";
  const host = document.createElement("div");
  host.style.cssText = `padding-top:${FRAME_HEADER}px;block-size:${height - FRAME_HEADER}px;box-sizing:border-box;`;
  frameEl.appendChild(host);
  document.body.appendChild(frameEl);
  root = createRoot(host);
  root.render(
    createElement(RoomView, {
      seat: "host",
      embedded: true,
      alertsInFrame: true,
      viewerWidth: "phone-landscape",
      title: "Aligned dialogue",
      sessionName: "Session 3",
      people: [ME, GUEST],
      phase: { kind: "live", take: 1, clockSec: 60 },
      notes: [],
      selfName: "Maya",
      lookingIn: 0,
      defaultNotesOpen: false,
      collapseNotesInTake: true,
      unreadStore: new UnreadStore(),
      endRoom: { busy: false, onEnd: noop },
      onInvite: noop,
      onStartTake: noop,
      onStopTake: noop,
      onSendNote: noop,
      onMute: noop,
      onComment: noop,
      onPause: noop,
      onMore: noop,
    }),
  );
  await document.fonts.ready;
  await frame();
  await frame();
  const peek = host.querySelector(".sys-room-view-peek") as HTMLElement;
  await userEvent.click(peek);
  await frame();
  await frame();
  return host;
}

/** What useRoomSheetFloor measures: the room under the header up to the dock's foot (a row dock's top, a column dock's bottom), and the live root size its 4 rem floor is taken from. */
function slotUnderHeader(host: HTMLElement) {
  const header = rect(host.querySelector(".sys-room-view-header") as Element);
  const dock = rect(host.querySelector(".sys-room-view-dock") as Element);
  const foot =
    dock.width > document.documentElement.clientWidth / 2
      ? dock.top
      : dock.bottom;
  const rootPx = Number.parseFloat(
    getComputedStyle(document.documentElement).fontSize,
  );
  return { slot: foot - header.bottom, rootPx };
}

const sheetRoot = () =>
  document.querySelector(
    ".bottom-sheet-root:has(> .bottom-sheet.sys-room-comments)",
  ) as HTMLElement;

describe("the host Room sheet under a Safari viewport pan (#4660)", () => {
  it("runs with a coarse pointer", () => {
    expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  });

  for (const [pan, again] of [
    [50, 83],
    [0, 50],
  ] as const) {
    it(`keeps the sheet top at the room header's foot as the pan goes ${pan} to ${again}, 667x375`, async () => {
      setPan(pan);
      const host = await openCommentsSheet(667, 375);
      const header = host.querySelector(".sys-room-view-header") as Element;
      expect(sheetRoot(), "the Comments sheet is open").not.toBeNull();
      expect(
        document.documentElement.style.getPropertyValue("--room-sheet-top"),
        "the room header's foot is published",
      ).not.toBe("");
      expect(
        Math.abs(rect(sheetRoot()).top - rect(header).bottom),
        `sheet top ${rect(sheetRoot()).top} vs header foot ${rect(header).bottom} at pan ${pan}`,
      ).toBeLessThanOrEqual(1);
      // The pan moves with no resize of the room, as Safari's does.
      setPan(again);
      await frame();
      await frame();
      expect(
        Math.abs(rect(sheetRoot()).top - rect(header).bottom),
        `sheet top ${rect(sheetRoot()).top} vs header foot ${rect(header).bottom} at pan ${again}`,
      ).toBeLessThanOrEqual(1);
    });
  }

  it("publishes the header foot minus the pan at 200% text, 667x375, where the slot clears the 4 rem floor", async () => {
    document.documentElement.style.fontSize = "200%";
    setPan(50);
    const host = await openCommentsSheet(667, 375);
    const header = host.querySelector(".sys-room-view-header") as Element;
    const { slot, rootPx } = slotUnderHeader(host);
    expect(
      slot,
      "the slot under the header clears 4 rem",
    ).toBeGreaterThanOrEqual(4 * rootPx);
    expect(
      Number.parseFloat(
        document.documentElement.style.getPropertyValue("--room-sheet-top"),
      ),
      "the token is the header foot minus the pan",
    ).toBeCloseTo(rect(header).bottom - 50, 0);
    expect(sheetRoot(), "the Comments sheet is open").not.toBeNull();
    expect(
      Math.abs(rect(sheetRoot()).top - rect(header).bottom),
      `sheet top ${rect(sheetRoot()).top} vs header foot ${rect(header).bottom}`,
    ).toBeLessThanOrEqual(1);
  });

  it("falls back to the frame's header foot plus the pan when the slot is under 4 rem, 300% text, 667x375", async () => {
    document.documentElement.style.fontSize = "300%";
    setPan(50);
    const host = await openCommentsSheet(667, 375);
    const { slot, rootPx } = slotUnderHeader(host);
    expect(slot, "the slot under the header is under 4 rem").toBeLessThan(
      4 * rootPx,
    );
    expect(
      document.documentElement.style.getPropertyValue("--room-sheet-top"),
      "the room has no space for the header floor, so the token is absent",
    ).toBe("");
    expect(sheetRoot(), "the Comments sheet is open").not.toBeNull();
    expect(
      Math.abs(rect(sheetRoot()).top - (FRAME_HEADER + 50)),
      `sheet top ${rect(sheetRoot()).top} vs ${FRAME_HEADER + 50}`,
    ).toBeLessThanOrEqual(1);
  });
});

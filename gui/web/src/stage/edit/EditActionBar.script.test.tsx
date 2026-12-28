import { act, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { clearClipboard } from "../../edit/clipboard";
import { useDawStore } from "../../state/dawStore";
import {
  EDIT_SELECTIONS,
  editFixtureProject,
  MIRA,
} from "../../test/actionBarFixtures";
import { EditActionBar } from "./EditActionBar";

type Box = { left: number; top: number; right: number; bottom: number };

const HEADER: Box = { left: 700, top: 50, right: 1000, bottom: 100 };
const BODY: Box = { left: 700, top: 100, right: 1000, bottom: 700 };
const CORNER: Box = { left: 300, top: 690, right: 640, bottom: 740 };
const LINE = 26;
const BAR = { width: 200, height: 40 };

const domRect = (r: Box) =>
  ({
    ...r,
    x: r.left,
    y: r.top,
    width: r.right - r.left,
    height: r.bottom - r.top,
  }) as DOMRect;

let scrolled = 0;

function wordBox(index: number): Box {
  const line = Math.floor(index / 3);
  const column = index % 3;
  const top = 110 + line * LINE - scrolled;
  return {
    left: 720 + column * 80,
    top,
    right: 720 + column * 80 + 70,
    bottom: top + LINE,
  };
}

function Script({
  words = 9,
  selected,
  corner = true,
  hint = null,
}: {
  words?: number;
  selected: readonly number[];
  corner?: boolean;
  hint?: Box | null;
}) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  const at = (get: () => Box) => (el: HTMLElement | null) => {
    if (el) el.getBoundingClientRect = () => domRect(get());
  };
  return (
    <div ref={setRoot}>
      <div className="edit-timeline-col">
        {corner ? <div className="edit-corner" ref={at(() => CORNER)} /> : null}
      </div>
      <section className="sys-script">
        <div className="sys-script-header" ref={at(() => HEADER)} />
        <div
          className="sys-script-body"
          style={{ overflowY: "auto" }}
          ref={at(() => BODY)}
        >
          {[...Array(words).keys()].map((index) => (
            <button
              type="button"
              key={index}
              className="sys-script-word"
              data-word-key={`${MIRA}::${index}`}
              data-selected={selected.includes(index) ? "" : undefined}
              ref={at(() => wordBox(index))}
            />
          ))}
        </div>
        {hint ? (
          <div
            className="sys-coach-tip sys-coach-tip--at"
            role="note"
            ref={at(() => hint)}
          />
        ) : null}
      </section>
      <EditActionBar form="floating" root={root} />
    </div>
  );
}

function host(startWordIndex: number, endWordIndex: number) {
  useDawStore.setState({
    project: editFixtureProject(),
    projectPath: "/tmp/episode",
    guestMode: null,
    shareCapabilities: null,
    selection: {
      ...EDIT_SELECTIONS.liveWords,
      startWordIndex,
      endWordIndex,
    } as never,
    rangeArmed: false,
    rangeBusy: false,
    joinMutationInFlight: false,
    sessionRegion: null,
    inspectorKey: null,
    playheadSec: 8,
    statusAnnouncement: "",
  });
}

const barBox = (): Box => {
  const bar = screen.getByRole("toolbar", { name: "Selection actions" });
  const left = Number.parseFloat(bar.style.left);
  const top = Number.parseFloat(bar.style.top);
  return {
    left,
    top,
    right: left + BAR.width,
    bottom: top + BAR.height,
  };
};

const meets = (a: Box, b: Box) =>
  a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;

function scrollTo(next: number) {
  act(() => {
    scrolled = next;
    window.dispatchEvent(new Event("scroll"));
  });
}

describe("the floating word bar over the Script", () => {
  beforeEach(() => {
    scrolled = 0;
    clearRegisteredCommands();
    registerDawCommands();
    clearClipboard();
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(
      BAR.height,
    );
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(
      BAR.width,
    );
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("sits below a mid-turn selection and leaves the line above to a click", () => {
    host(5, 5);
    render(<Script selected={[5]} />);
    const bar = barBox();
    expect(bar.top).toBeGreaterThanOrEqual(wordBox(5).bottom);
    for (const above of [0, 1, 2].map(wordBox))
      expect(meets(bar, above)).toBe(false);
  });

  it("sits below a selection on the first line, not over the Script header", () => {
    host(1, 1);
    render(<Script selected={[1]} />);
    const bar = barBox();
    expect(bar.top).toBeGreaterThanOrEqual(wordBox(1).bottom);
    expect(meets(bar, HEADER)).toBe(false);
  });

  it("hangs below the last line of a selection that spans lines", () => {
    host(1, 7);
    render(<Script selected={[1, 2, 3, 4, 5, 6, 7]} />);
    expect(barBox().top).toBeGreaterThanOrEqual(wordBox(7).bottom);
  });

  it("docks in the corner row, clear of the header, once the selection scrolls away", () => {
    host(5, 5);
    render(<Script selected={[5]} />);
    scrollTo(400);
    const bar = barBox();
    expect(meets(bar, HEADER)).toBe(false);
    expect(meets(bar, BODY)).toBe(false);
    expect(bar.right).toBeLessThanOrEqual(CORNER.left);
    expect(bar.top).toBeGreaterThanOrEqual(CORNER.top - BAR.height);
  });

  it("flips above the last visible line when no room is left below it", () => {
    host(5, 5);
    render(<Script selected={[5]} />);
    scrollTo(-(BODY.bottom - wordBox(5).bottom - LINE));
    const bar = barBox();
    expect(bar.bottom).toBeLessThanOrEqual(wordBox(5).top);
    expect(meets(bar, HEADER)).toBe(false);
  });

  it("starts below the touch hint that hangs under the selection", () => {
    host(5, 5);
    const hint: Box = { left: 720, top: 170, right: 940, bottom: 214 };
    render(<Script selected={[5]} hint={hint} />);
    const bar = barBox();
    expect(meets(bar, hint)).toBe(false);
    expect(bar.top).toBeGreaterThanOrEqual(hint.bottom);
  });

  it("moves clear of a touch hint that appears after the bar is placed", async () => {
    host(5, 5);
    const hint: Box = { left: 720, top: 170, right: 940, bottom: 214 };
    const view = render(<Script selected={[5]} />);
    expect(barBox().top).toBeLessThan(hint.bottom);
    view.rerender(<Script selected={[5]} hint={hint} />);
    await waitFor(() => expect(meets(barBox(), hint)).toBe(false));
  });

  it("keeps its left edge while the selection grows across a line", () => {
    host(1, 1);
    const view = render(<Script selected={[1]} />);
    const left = barBox().left;
    for (const end of [2, 3, 4, 7]) {
      host(1, end);
      view.rerender(
        <Script selected={Array.from({ length: end }, (_, i) => i + 1)} />,
      );
      expect(barBox().left).toBe(left);
    }
  });

  it("hides while a knob is held and shows again, placed, on release", async () => {
    host(5, 5);
    render(<Script selected={[5]} />);
    const section = document.querySelector(".sys-script") as HTMLElement;
    const bar = () =>
      document.querySelector(".sys-actions--floating") as HTMLElement;
    act(() => section.setAttribute("data-handle-grabbed", ""));
    await waitFor(() => expect(bar().style.visibility).toBe("hidden"));
    act(() => section.removeAttribute("data-handle-grabbed"));
    await waitFor(() => expect(bar().style.visibility).toBe(""));
  });

  it("falls to the foot of the Script body when no corner is drawn", () => {
    host(5, 5);
    render(<Script selected={[5]} corner={false} />);
    scrollTo(400);
    const bar = barBox();
    expect(meets(bar, HEADER)).toBe(false);
    expect(bar.bottom).toBeLessThanOrEqual(BODY.bottom);
  });

  it("treats the word as pinned once it scrolls under the header, even if a handle after-box still peeks below", () => {
    host(0, 0);
    const view = render(<Script selected={[0]} />);
    const handle = document.createElement("span");
    handle.className = "sys-handle";
    handle.dataset.edge = "end";
    const knob = document.createElement("span");
    knob.className = "sys-handle-knob";
    knob.getBoundingClientRect = () =>
      domRect({ left: 720, top: 100, right: 744, bottom: 188 });
    handle.appendChild(knob);
    document.querySelector(".sys-script")?.appendChild(handle);
    scrollTo(110 - BODY.top + LINE);
    view.rerender(<Script selected={[0]} />);
    const bar = barBox();
    expect(meets(bar, BODY)).toBe(false);
    expect(bar.right).toBeLessThanOrEqual(CORNER.left);
  });
});

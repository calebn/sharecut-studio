import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { resolveTrackId } from "./targets";

function mount(html: string) {
  document.body.innerHTML = html;
}

function el(id: string): HTMLElement {
  return document.getElementById(id) as HTMLElement;
}

function keyboardFocus(id: string, key = "Tab") {
  window.dispatchEvent(new KeyboardEvent("keydown", { key }));
  el(id).focus();
}

function pointerFocus(id: string) {
  window.dispatchEvent(new Event("pointerdown"));
  el(id).focus();
}

const HEADERS = `<div class="sys-track" data-header-track-id="guest"><button id="g">g</button></div><div class="sys-track" data-header-track-id="host"><button id="h">h</button></div>`;

const RANGE_ON_HOST = {
  kind: "range" as const,
  target: {
    kind: "exact_range" as const,
    intervals: [{ start: 1, end: 2 }],
    track_ids: ["host"],
    clips: [],
    media_seals: {},
  },
};

describe("resolveTrackId", () => {
  beforeEach(() => {
    useDawStore.setState({ selection: null });
  });

  afterEach(() => {
    document.body.innerHTML = "";
    window.dispatchEvent(new Event("pointerdown"));
  });

  it("takes args.trackId before anything focused or selected", () => {
    mount(HEADERS);
    keyboardFocus("g");
    useDawStore.setState({ selection: { kind: "track", trackId: "host" } });
    expect(resolveTrackId({ trackId: "ref" })).toBe("ref");
  });

  it("takes a selected clip's track over keyboard focus elsewhere", () => {
    mount(HEADERS);
    keyboardFocus("g");
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
    expect(resolveTrackId({})).toBe("host");
  });

  it("takes a selected track over keyboard focus elsewhere", () => {
    mount(HEADERS);
    keyboardFocus("g");
    useDawStore.setState({ selection: { kind: "track", trackId: "host" } });
    expect(resolveTrackId({})).toBe("host");
  });

  it("takes a range's first track over keyboard focus elsewhere", () => {
    mount(HEADERS);
    keyboardFocus("g");
    useDawStore.setState({ selection: RANGE_ON_HOST });
    expect(resolveTrackId({})).toBe("host");
  });

  it("falls back to the header the keyboard focused when nothing is selected", () => {
    mount(HEADERS);
    keyboardFocus("g");
    expect(resolveTrackId({})).toBe("guest");
  });

  it("falls back to the lane item the keyboard focused when nothing is selected", () => {
    mount(
      `<div class="lane-row" data-track-id="guest"><button id="c" class="clip-hit">x</button></div>`,
    );
    keyboardFocus("c");
    expect(resolveTrackId({})).toBe("guest");
  });

  it("is null when focus is outside any track and nothing is selected", () => {
    mount(`<button id="o">x</button>${HEADERS}`);
    keyboardFocus("o");
    expect(resolveTrackId({})).toBeNull();
  });

  it("is null with nothing focused and nothing selected", () => {
    expect(resolveTrackId({})).toBeNull();
  });

  it("never counts focus a pointer made, even after a later key such as Shift", () => {
    mount(HEADERS);
    pointerFocus("g");
    window.dispatchEvent(new KeyboardEvent("keydown", { key: "Shift" }));
    expect(resolveTrackId({})).toBeNull();
  });

  it("counts a Tab to another header after pointer focus", () => {
    mount(HEADERS);
    pointerFocus("g");
    keyboardFocus("h");
    expect(resolveTrackId({})).toBe("host");
  });

  it("stops counting once focus leaves or a pointer presses", () => {
    mount(HEADERS);
    keyboardFocus("g");
    el("g").blur();
    expect(resolveTrackId({})).toBeNull();
    keyboardFocus("g");
    expect(resolveTrackId({})).toBe("guest");
    window.dispatchEvent(new Event("pointerdown"));
    expect(resolveTrackId({})).toBeNull();
  });

  it("returns what develop did for a selection that names no track, whatever has keyboard focus", () => {
    mount(HEADERS);
    keyboardFocus("g");
    const selections = [
      { kind: "pending", id: "p1", trackId: "host" },
      { kind: "seam", id: "eb:a:b", trackId: "host" },
      { kind: "appliedMute", id: "m1", trackId: "host" },
      { kind: "envelope", trackId: "host" },
      { kind: "chapter", id: "ch1", time: 1 },
    ] as const;
    for (const selection of selections) {
      useDawStore.setState({ selection: selection as never });
      expect(resolveTrackId({}), selection.kind).toBeNull();
    }
  });

  it("returns null for a words selection with keyboard focus on a header", () => {
    mount(HEADERS);
    keyboardFocus("g");
    useDawStore.setState({
      selection: {
        kind: "transcriptRange",
        trackId: "host",
        start: 0,
        end: 1,
      } as never,
    });
    expect(resolveTrackId({})).toBeNull();
  });
});

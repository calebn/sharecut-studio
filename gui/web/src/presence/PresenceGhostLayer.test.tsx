import { act, render } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { timelineViewportRegistry } from "../state/timelineViewportRegistry";
import { expectNoA11yViolations } from "../test/a11y";
import { sessionRoster } from "../test/fixtures";
import { isLaneCursor, lanePointerPoint } from "./lanePointer";
import { PresenceGhostLayer } from "./PresenceGhostLayer";
import * as identity from "./personIdentity";
import {
  resetShowOthersPointersForTests,
  SHOW_POINTERS_STORAGE_KEY,
  setShowOthersPointers,
} from "./pointerPreference";
import { presenceCursorFromPointer } from "./usePresenceCursorSource";

describe("PresenceGhostLayer", () => {
  it("renders nothing when there are no remote anchor cursors", () => {
    useDawStore.setState({
      localClientId: "me",
      sessionClients: sessionRoster([{ client_id: "me", role: "viewer" }]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const { container } = render(<PresenceGhostLayer rootRef={rootRef} />);
    expect(container.querySelector(".presence-ghost-layer")).toBeNull();
  });

  it("hides an unresolved anchor", () => {
    useDawStore.setState({
      localClientId: "me",
      sessionClients: sessionRoster([
        { client_id: "me", role: "viewer" },
        {
          client_id: "them",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: {
            display_name: "Ada",
            cursor: { anchor: "audition:fx", x: 0.5, y: 0.5 },
          },
        },
      ]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const { container } = render(
      <div ref={rootRef}>
        <PresenceGhostLayer rootRef={rootRef} />
      </div>,
    );
    const ghost = container.querySelector(
      ".presence-cursor--ghost",
    ) as HTMLElement;
    expect(ghost).toBeTruthy();
  });

  it("renders a ghost selection for a remote transcript word", () => {
    useDawStore.setState({
      localClientId: "me",
      sessionClients: sessionRoster([
        { client_id: "me", role: "viewer" },
        {
          client_id: "them",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: {
            display_name: "Ada",
            selection: {
              kind: "transcriptWord",
              track_id: "host",
              word_index: 0,
            },
          },
        },
      ]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const { container } = render(
      <div ref={rootRef}>
        <span data-presence-anchor="transcript:word:host:0">hello</span>
        <PresenceGhostLayer rootRef={rootRef} />
      </div>,
    );
    expect(container.querySelector(".presence-selection--ghost")).toBeTruthy();
  });

  it("does not render the local client's ghost", async () => {
    useDawStore.setState({
      localClientId: "me",
      sessionClients: sessionRoster([
        {
          client_id: "me",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: { cursor: { anchor: "audition:fx", x: 0.5, y: 0.5 } },
        },
      ]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const { container } = render(<PresenceGhostLayer rootRef={rootRef} />);
    expect(container.querySelector(".presence-cursor--ghost")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("drops a ghost for a peer that stops heartbeating with no other store change", () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    try {
      useDawStore.setState({
        localClientId: "me",
        sessionClients: sessionRoster([
          { client_id: "me", role: "viewer" },
          {
            client_id: "them",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: {
              display_name: "Ada",
              cursor: { anchor: "audition:fx", x: 0.5, y: 0.5 },
            },
          },
        ]),
      });
      const rootRef = createRef<HTMLDivElement>();
      const { container } = render(
        <div ref={rootRef}>
          <PresenceGhostLayer rootRef={rootRef} />
        </div>,
      );
      expect(container.querySelector(".presence-cursor--ghost")).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(35_000);
      });
      expect(container.querySelector(".presence-cursor--ghost")).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it("tags two ghosts both called Guest with their numbers", () => {
    const guest = (client_id: string, seat: number) => ({
      client_id,
      role: "viewer",
      seat: { base: "Guest", n: seat },
      last_seen_ns: Date.now() * 1e6,
      meta: {
        display_name: "Guest",
        cursor: { anchor: "audition:near", x: 0.5, y: 0.5 },
      },
    });
    useDawStore.setState({
      localClientId: "me",
      sessionClients: sessionRoster([
        { client_id: "me", role: "viewer" },
        guest("g1", 1),
        guest("g2", 2),
      ]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const { container } = render(
      <div ref={rootRef}>
        <PresenceGhostLayer rootRef={rootRef} />
      </div>,
    );
    expect(
      [...container.querySelectorAll(".presence-cursor-tag")].map(
        (tag) => tag.textContent,
      ),
    ).toEqual(["Guest", "Guest ·2"]);
  });

  it("a PresenceDelta for one client re-renders only that client's ghost row", () => {
    const clients = ["a", "b", "c", "d", "e"].map((id) => ({
      client_id: id,
      role: "viewer",
      last_seen_ns: Date.now() * 1e6,
      meta: {
        display_name: id.toUpperCase(),
        cursor: { anchor: `audition:${id}`, x: 0.5, y: 0.5 },
      },
    }));
    useDawStore.setState({
      localClientId: "me",
      sessionRosterVersion: 5,
      sessionClients: sessionRoster([
        { client_id: "me", role: "viewer" },
        ...clients,
      ]),
    });
    const rootRef = createRef<HTMLDivElement>();
    const spy = vi.spyOn(identity, "usePersonIdentity");
    render(
      <div ref={rootRef}>
        <PresenceGhostLayer rootRef={rootRef} />
      </div>,
    );
    expect(spy.mock.calls.map(([id]) => id).sort()).toEqual([
      "a",
      "b",
      "c",
      "d",
      "e",
    ]);
    spy.mockClear();

    act(() => {
      useDawStore
        .getState()
        .applyPresenceDelta("a", { meta: { display_name: "A2" } }, 5);
    });

    expect(spy.mock.calls.map(([id]) => id)).toEqual(["a"]);
  });

  it("moves and hides a ghost when a peer's cursor changes but the roster length stays the same", () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    try {
      const remote = (anchor: string) =>
        sessionRoster([
          { client_id: "me", role: "viewer" },
          {
            client_id: "them",
            role: "viewer",
            last_seen_ns: Date.now() * 1e6,
            meta: {
              display_name: "Ada",
              cursor: { anchor, x: 0, y: 0 },
            },
          },
        ]);
      useDawStore.setState({
        localClientId: "me",
        sessionClients: remote("audition:near"),
      });
      const rectAt = (left: number, top: number) =>
        ({
          left,
          top,
          right: left + 100,
          bottom: top + 50,
          width: 100,
          height: 50,
        }) as DOMRect;
      const rootRef = createRef<HTMLDivElement>();
      const { container } = render(
        <div ref={rootRef}>
          <span data-presence-anchor="audition:near" />
          <span data-presence-anchor="audition:far" />
          <PresenceGhostLayer rootRef={rootRef} />
        </div>,
      );
      const near = container.querySelector(
        '[data-presence-anchor="audition:near"]',
      ) as HTMLElement;
      const far = container.querySelector(
        '[data-presence-anchor="audition:far"]',
      ) as HTMLElement;
      near.getBoundingClientRect = () => rectAt(100, 100);
      far.getBoundingClientRect = () => rectAt(500, 100);
      const ghost = container.querySelector(
        ".presence-cursor--ghost",
      ) as HTMLElement;

      act(() => {
        vi.advanceTimersByTime(50);
      });
      expect(ghost.style.display).toBe("");
      expect(ghost.style.left).toBe("100px");

      act(() => {
        useDawStore.setState({ sessionClients: remote("audition:far") });
      });
      act(() => {
        vi.advanceTimersByTime(50);
      });
      expect(Number.parseFloat(ghost.style.left)).toBeGreaterThan(100);

      act(() => {
        useDawStore.setState({ sessionClients: remote("audition:gone") });
      });
      act(() => {
        vi.advanceTimersByTime(50);
      });
      expect(ghost.style.display).toBe("none");
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("lane pointers", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  const rect = (left: number, top: number, width: number, height: number) =>
    ({
      left,
      top,
      right: left + width,
      bottom: top + height,
      width,
      height,
      x: left,
      y: top,
    }) as DOMRect;

  let hitTest: ReturnType<typeof vi.spyOn>;

  /** Lanes start 200px in; the host lane is 80px tall, 40px down. */
  function lanes(): HTMLElement {
    const lanesEl = document.createElement("div");
    lanesEl.getBoundingClientRect = () => rect(200, 100, 2000, 400);
    for (const [id, top] of [
      ["guest", 100],
      ["host", 140],
    ] as const) {
      const row = document.createElement("div");
      row.className = "lane-row";
      row.dataset.trackId = id;
      row.getBoundingClientRect = () =>
        rect(200, top, 2000, id === "host" ? 80 : 40);
      lanesEl.append(row);
    }
    document.body.append(lanesEl);
    // Nothing covers the lanes: every point hits the host lane.
    hitTest = vi
      .spyOn(document, "elementFromPoint")
      .mockReturnValue(lanesEl.lastElementChild);
    return lanesEl;
  }

  const laneCursor = { t_sec: 3, track_id: "host", lane_pos: 1.25 };

  it("places a pointer at this viewer's zoom, in the same share of the sender's lane", () => {
    const lanesEl = lanes();
    try {
      expect(lanePointerPoint(laneCursor, lanesEl, 50)).toEqual({
        left: 350,
        top: 160,
      });
      expect(
        lanePointerPoint({ ...laneCursor, lane_pos: null }, lanesEl, 50),
      ).toEqual({ left: 350, top: 180 });
    } finally {
      lanesEl.remove();
    }
  });

  /** Two equal rows (guest, then host) from the top of a lanes element. */
  function equalLanes(left: number, top: number, rowHeight: number) {
    const lanesEl = document.createElement("div");
    lanesEl.getBoundingClientRect = () => rect(left, top, 2000, rowHeight * 2);
    ["guest", "host"].forEach((id, i) => {
      const row = document.createElement("div");
      row.className = "lane-row";
      row.dataset.trackId = id;
      row.getBoundingClientRect = () =>
        rect(left, top + i * rowHeight, 2000, rowHeight);
      lanesEl.append(row);
    });
    document.body.append(lanesEl);
    return { lanesEl, host: lanesEl.lastElementChild as HTMLElement };
  }

  it("puts the pointer where the sender's own pointer was, at each viewer's zoom and lane height", () => {
    // Sender: 60px lanes at zoom 100, pointer 30px into host at 3 s.
    const sender = equalLanes(200, 100, 60);
    const recv = equalLanes(50, 300, 80);
    try {
      const cursor = presenceCursorFromPointer(
        sender.host,
        500,
        190,
        sender.lanesEl,
        0,
        100,
        60,
      );
      expect(cursor).toEqual({ t_sec: 3, track_id: "host", lane_pos: 1.5 });
      if (!isLaneCursor(cursor)) throw new Error("expected a lane cursor");
      vi.spyOn(document, "elementFromPoint").mockReturnValue(recv.host);
      // Receiver: 80px lanes at zoom 40, so halfway down its own host lane.
      expect(lanePointerPoint(cursor, recv.lanesEl, 40)).toEqual({
        left: 170,
        top: 420,
      });
    } finally {
      sender.lanesEl.remove();
      recv.lanesEl.remove();
    }
  });

  it("hides a pointer on a lane this viewer cannot see or under something on top", () => {
    const lanesEl = lanes();
    try {
      expect(
        lanePointerPoint({ ...laneCursor, track_id: "gone" }, lanesEl, 50),
      ).toBeNull();
      expect(lanePointerPoint(laneCursor, null, 50)).toBeNull();
      expect(lanePointerPoint(laneCursor, lanesEl, 0)).toBeNull();
      hitTest.mockReturnValue(document.body);
      expect(lanePointerPoint(laneCursor, lanesEl, 50)).toBeNull();
    } finally {
      lanesEl.remove();
    }
  });

  function rosterWithLaneCursor() {
    useDawStore.setState({
      localClientId: "me",
      zoomPxPerSec: 50,
      sessionClients: sessionRoster([
        { client_id: "me", role: "viewer" },
        {
          client_id: "them",
          role: "viewer",
          last_seen_ns: Date.now() * 1e6,
          meta: { display_name: "Ada", cursor: laneCursor },
        },
      ]),
    });
  }

  it("draws another person's pointer over the lanes", () => {
    vi.useFakeTimers({ now: 1_800_000_000_000 });
    const lanesEl = lanes();
    timelineViewportRegistry.setLanesElement(lanesEl);
    try {
      rosterWithLaneCursor();
      const rootRef = createRef<HTMLDivElement>();
      const { container } = render(
        <div ref={rootRef}>
          <PresenceGhostLayer rootRef={rootRef} />
        </div>,
      );
      const ghost = container.querySelector(
        ".presence-cursor--ghost",
      ) as HTMLElement;
      act(() => {
        vi.advanceTimersByTime(50);
      });
      expect(ghost.style.display).toBe("");
      expect(ghost.style.left).toBe("350px");
      expect(ghost.style.top).toBe("160px");
    } finally {
      timelineViewportRegistry.setLanesElement(null);
      lanesEl.remove();
      vi.useRealTimers();
    }
  });

  it("draws no pointers when this viewer turned them off, and draws them again when turned on", () => {
    rosterWithLaneCursor();
    resetShowOthersPointersForTests();
    act(() => setShowOthersPointers(false));
    try {
      const rootRef = createRef<HTMLDivElement>();
      const { container } = render(
        <div ref={rootRef}>
          <PresenceGhostLayer rootRef={rootRef} />
        </div>,
      );
      expect(container.querySelector(".presence-cursor--ghost")).toBeNull();
      expect(localStorage.getItem(SHOW_POINTERS_STORAGE_KEY)).toBe("off");
      act(() => setShowOthersPointers(true));
      expect(container.querySelector(".presence-cursor--ghost")).not.toBeNull();
    } finally {
      act(() => setShowOthersPointers(true));
    }
  });
});

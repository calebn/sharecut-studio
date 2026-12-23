import { act, render, waitFor } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import {
  FakeResizeObserver,
  stubResizeObserver,
} from "../../test/resizeObserver";
import { useShortFrame } from "./useShortFrame";

/**
 * The fold is a measured fit. jsdom lays nothing out and the test setup's
 * ResizeObserver never fires, so a re-measure that happens here is one the
 * hook asked for itself.
 */

vi.mock("../hosts/ReviewHost", () => ({ ReviewHost: () => null }));

let FRAME = 380;

function Frame() {
  const ref = useRef<HTMLDivElement>(null);
  const folded = useShortFrame(ref);
  const stage = useDawStore((s) => s.stage);
  return (
    <div ref={ref} data-folded={folded ? "yes" : "no"}>
      <div className="stage-frame-header" />
      <div className="stage-frame-player" />
      {stage === "edit" ? <div className="phone-edit-bar" /> : null}
    </div>
  );
}

/** An Edit frame whose rows exist only on one surface, so the fit changes with no stage switch. */
function EditFrame() {
  const ref = useRef<HTMLDivElement>(null);
  const folded = useShortFrame(ref);
  const surface = useDawStore((s) => s.editSurface);
  return (
    <div ref={ref} data-folded={folded ? "yes" : "no"}>
      <div className="stage-frame-header" />
      <div className="stage-frame-player" />
      {surface === "text" ? <div className="phone-edit-bar" /> : null}
    </div>
  );
}

function Dock() {
  const filled = useDawStore((s) => s.project != null);
  return (
    <div className="edit-dock">
      {filled ? <button type="button" aria-label="Loaded action" /> : null}
    </div>
  );
}

function DockFrame() {
  const ref = useRef<HTMLDivElement>(null);
  const folded = useShortFrame(ref);
  return (
    <div ref={ref} data-folded={folded ? "yes" : "no"}>
      <div className="stage-frame-header" />
      <div className="stage-frame-player" />
      <Dock />
    </div>
  );
}

/** Record: no Player element, and a tab bar that stretches unless it is measured at its natural height. */
function RecordFrame() {
  const ref = useRef<HTMLDivElement>(null);
  const folded = useShortFrame(ref);
  return (
    <div ref={ref} data-folded={folded ? "yes" : "no"}>
      <div className="stage-frame-header" />
      <div className="stage-frame-tabs" />
    </div>
  );
}

function sizeOf(el: Element): number {
  if (el.classList.contains("stage-frame-tabs")) {
    return (el as HTMLElement).style.alignSelf === "start" ? 56 : 682;
  }
  if (el.classList.contains("stage-frame-header")) return 60;
  if (el.classList.contains("stage-frame-player")) return 80;
  if (el.classList.contains("phone-edit-bar")) return 60;
  if (el.classList.contains("edit-dock")) return el.childElementCount ? 60 : 0;
  if (el.classList.contains("dv-dock")) return el.childElementCount ? 68 : 0;
  if (el.hasAttribute("data-folded")) return FRAME;
  const style = (el as HTMLElement).style.blockSize;
  if (style.includes("--deliver-list-min")) return 320;
  if (style.includes("--stage-stacked-lanes-min")) return 200;
  if (style.includes("--stage-record-room-min")) return 250;
  if (style.includes("--phone-edit-rows-height")) return 60;
  if (style.includes("--phone-edit-corner-height")) return 40;
  if (style.includes("--lane-height")) return 84;
  return 0;
}

beforeEach(() => {
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
    function (this: Element) {
      return { height: sizeOf(this) } as DOMRect;
    },
  );
  useDawStore.setState({ stage: "review", editSurface: "lanes" });
  FRAME = 380;
});

afterEach(() => {
  vi.restoreAllMocks();
  delete document.documentElement.dataset.frameShort;
  delete document.documentElement.dataset.shell;
});

describe("useShortFrame", () => {
  it("measures the tab bar at its natural height on a frame with no Player", () => {
    useDawStore.setState({ stage: "record" });
    const { container } = render(<RecordFrame />);
    // 60 + 0 + 56 + 250 (the Record room's floor) fits 380; the stretched 682 would not.
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "no",
    );
    const tabs = container.querySelector<HTMLElement>(".stage-frame-tabs");
    expect(tabs?.style.alignSelf).toBe("");
  });

  it("folds Record on a short frame by the room's floor, not the Edit lanes' floor", () => {
    useDawStore.setState({ stage: "record" });
    // 60 + 56 + 250 = 366 does not fit 320; the Edit floor (200) would give 316, which does.
    FRAME = 320;
    const { container } = render(<RecordFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "yes",
    );
    expect("frameShort" in document.documentElement.dataset).toBe(true);
  });

  it("re-measures the fold on a stage switch, with no resize to report it", () => {
    const { container } = render(<Frame />);
    const frame = () => container.firstElementChild as HTMLElement;
    // Review: 60 + 80 + 200 fits 380.
    expect(frame().dataset.folded).toBe("no");
    expect("frameShort" in document.documentElement.dataset).toBe(false);

    // Edit adds the 60 px rows: 400 does not.
    act(() => useDawStore.getState().openStage("edit"));
    expect(frame().dataset.folded).toBe("yes");
    expect("frameShort" in document.documentElement.dataset).toBe(true);

    act(() => useDawStore.getState().openStage("review"));
    expect(frame().dataset.folded).toBe("no");
    expect("frameShort" in document.documentElement.dataset).toBe(false);
  });

  it("measures once at mount", () => {
    useDawStore.setState({ stage: "edit" });
    const { container } = render(<Frame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "yes",
    );
  });

  it("re-measures the fold when the Edit surface changes on the same stage", () => {
    useDawStore.setState({ stage: "edit", editSurface: "lanes" });
    const { container } = render(<EditFrame />);
    const frame = () => container.firstElementChild as HTMLElement;
    // Lanes: 60 + 80 + 200 fits 380.
    expect(frame().dataset.folded).toBe("no");

    // The text surface adds the 60 px rows: 400 does not.
    act(() => useDawStore.getState().setEditSurface("text"));
    expect(frame().dataset.folded).toBe("yes");

    act(() => useDawStore.getState().setEditSurface("lanes"));
    expect(frame().dataset.folded).toBe("no");
  });
});

function BareFrame() {
  const ref = useRef<HTMLDivElement>(null);
  const folded = useShortFrame(ref);
  return (
    <div ref={ref} data-folded={folded ? "yes" : "no"}>
      <div className="stage-frame-header" />
      <div className="stage-frame-player" />
    </div>
  );
}

describe("useShortFrame before the Edit rows mount", () => {
  beforeEach(() => {
    document.documentElement.dataset.shell = "phone";
    useDawStore.setState({ stage: "edit", editSurface: "lanes" });
  });

  it("folds at the first measure when the reserved rows do not fit", () => {
    const { container } = render(<BareFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "yes",
    );
    expect("frameShort" in document.documentElement.dataset).toBe(true);
  });

  it("keeps a frame that holds the reserved rows whole", () => {
    FRAME = 500;
    const { container } = render(<BareFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "no",
    );
  });

  it("folds on the corner alone when the lanes it floats over would be left under their floor", () => {
    FRAME = 420;
    const { container } = render(<BareFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "yes",
    );
  });

  it("reserves nothing off the phone's shell", () => {
    delete document.documentElement.dataset.shell;
    const { container } = render(<BareFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "no",
    );
  });

  it("reserves nothing off the Edit stage", () => {
    useDawStore.setState({ stage: "review" });
    const { container } = render(<BareFrame />);
    expect((container.firstElementChild as HTMLElement).dataset.folded).toBe(
      "no",
    );
  });
});

describe("useShortFrame dock height", () => {
  let queued: Map<number, FrameRequestCallback>;
  let nextId: number;
  let cancelSpy: ReturnType<typeof vi.fn>;

  function flushRaf() {
    const entries = Array.from(queued.entries());
    queued.clear();
    for (const [, cb] of entries) {
      cb(16);
    }
  }

  beforeEach(() => {
    stubResizeObserver();
    queued = new Map();
    nextId = 1;
    cancelSpy = vi.fn((id: number) => {
      queued.delete(id);
    });
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      const id = nextId++;
      queued.set(id, cb);
      return id;
    });
    vi.stubGlobal("cancelAnimationFrame", cancelSpy);
    useDawStore.setState({ stage: "edit", project: null });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("folds when the always-mounted dock fills after the project loads (deferred past ResizeObserver delivery)", () => {
    const { container } = render(<DockFrame />);
    const frame = container.firstElementChild as HTMLElement;
    const dock = container.querySelector(".edit-dock") as HTMLElement;
    expect(frame.dataset.folded).toBe("no");
    expect("frameShort" in document.documentElement.dataset).toBe(false);

    act(() => useDawStore.setState({ project: minimalProject() }));
    act(() => FakeResizeObserver.of(dock).fire(dock));
    // Must not mutate root.dataset.frameShort synchronously during ResizeObserver delivery.
    expect("frameShort" in document.documentElement.dataset).toBe(false);
    expect(frame.dataset.folded).toBe("no");
    expect(queued.size).toBe(1);

    act(() => flushRaf());
    expect(frame.dataset.folded).toBe("yes");
    expect("frameShort" in document.documentElement.dataset).toBe(true);
  });

  it("coalesces rapid ResizeObserver notifications into one rAF measure and skips redundant writes", async () => {
    const { container } = render(<DockFrame />);
    const frame = container.firstElementChild as HTMLElement;
    const dock = container.querySelector(".edit-dock") as HTMLElement;
    let mutationCount = 0;
    const mo = new MutationObserver((records) => {
      for (const r of records) {
        if (r.attributeName === "data-frame-short") mutationCount += 1;
      }
    });
    mo.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-frame-short"],
    });

    let rafCalls = 0;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      rafCalls += 1;
      const id = nextId++;
      queued.set(id, cb);
      return id;
    });

    act(() => useDawStore.setState({ project: minimalProject() }));
    act(() => {
      const obs = FakeResizeObserver.of(dock);
      obs.fire(dock);
      obs.fire(dock);
      obs.fire(dock);
    });
    expect(rafCalls).toBe(1);
    expect(queued.size).toBe(1);
    expect("frameShort" in document.documentElement.dataset).toBe(false);
    await act(async () => {
      await Promise.resolve();
    });
    expect(mutationCount).toBe(0);

    await act(async () => {
      flushRaf();
      await Promise.resolve();
    });
    expect(frame.dataset.folded).toBe("yes");
    expect("frameShort" in document.documentElement.dataset).toBe(true);
    expect(mutationCount).toBe(1);

    // Steady unfolded resize skips redundant delete of data-frame-short.
    FRAME = 600;
    await act(async () => {
      FakeResizeObserver.of(dock).fire(dock);
      flushRaf();
      await Promise.resolve();
    });
    expect(frame.dataset.folded).toBe("no");
    mutationCount = 0;
    await act(async () => {
      FakeResizeObserver.of(dock).fire(dock);
      flushRaf();
      await Promise.resolve();
    });
    expect(mutationCount).toBe(0);
    mo.disconnect();
  });

  it("cancels any pending rAF cleanly on unmount", () => {
    const { container, unmount } = render(<DockFrame />);
    const dock = container.querySelector(".edit-dock") as HTMLElement;

    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(queued.size).toBe(1);
    const pendingId = Array.from(queued.keys())[0];

    unmount();
    expect(cancelSpy).toHaveBeenCalledWith(pendingId);
    expect(queued.size).toBe(0);
    expect("frameShort" in document.documentElement.dataset).toBe(false);
  });

  it("counts .dv-dock and --deliver-list-min on Deliver", () => {
    useDawStore.setState({ stage: "deliver", project: minimalProject() });
    FRAME = 500;
    function DeliverDockFrame() {
      const ref = useRef<HTMLDivElement>(null);
      const folded = useShortFrame(ref);
      return (
        <div ref={ref} data-folded={folded ? "yes" : "no"}>
          <div className="stage-frame-header" />
          <div className="stage-frame-player" />
          <div className="dv-dock">
            <button type="button">Export</button>
          </div>
        </div>
      );
    }
    const { container } = render(<DeliverDockFrame />);
    const frame = container.firstElementChild as HTMLElement;
    // 60 header + 80 player + 68 dv-dock + 320 list floor = 528 > 500 -> folds
    expect(frame.dataset.folded).toBe("yes");
  });

  it("measures again when the open stage's code arrives after the frame has drawn", async () => {
    vi.resetModules();
    const { useShortFrame: fresh } = await import("./useShortFrame");
    const { useDawStore: store } = await import("../../state/dawStore");
    const { useStageCode } = await import("../hosts/stageCode");
    store.setState({ stage: "review", guestMode: null });
    function Late() {
      const { Stage } = useStageCode("review");
      return Stage ? <div className="phone-edit-bar" /> : null;
    }
    function LateFrame() {
      const ref = useRef<HTMLDivElement>(null);
      const folded = fresh(ref);
      return (
        <div ref={ref} data-folded={folded ? "yes" : "no"}>
          <div className="stage-frame-header" />
          <div className="stage-frame-player" />
          <Late />
        </div>
      );
    }
    FRAME = 380;
    const { container } = render(<LateFrame />);
    expect(container.firstElementChild).toHaveAttribute("data-folded", "no");
    await waitFor(() =>
      expect(container.querySelector(".phone-edit-bar")).not.toBeNull(),
    );
    expect(container.firstElementChild).toHaveAttribute("data-folded", "yes");
  });
});

import { act, render } from "@testing-library/react";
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
  beforeEach(() => {
    stubResizeObserver();
    useDawStore.setState({ stage: "edit", project: null });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("folds when the always-mounted dock fills after the project loads", () => {
    const { container } = render(<DockFrame />);
    const frame = container.firstElementChild as HTMLElement;
    const dock = container.querySelector(".edit-dock") as HTMLElement;
    expect(frame.dataset.folded).toBe("no");

    act(() => useDawStore.setState({ project: minimalProject() }));
    act(() => FakeResizeObserver.of(dock).fire(dock));
    expect(frame.dataset.folded).toBe("yes");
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
});

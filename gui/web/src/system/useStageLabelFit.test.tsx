import { render } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import {
  NAME_FLOOR_REM,
  STAGE_LABEL_STEPS,
  useStageLabelFit,
} from "./useStageLabelFit";

function Header() {
  const host = useRef<HTMLElement>(null);
  useStageLabelFit(host);
  return (
    <header ref={host} className="sys-app-header-host">
      <div className="sys-app-header">
        <div className="sys-header-left">
          <button type="button" className="sys-header-project">
            <span className="sys-header-title">A long project name</span>
          </button>
        </div>
        <div className="sys-header-stages" />
        <div className="sys-header-right">
          <button type="button">Invite</button>
        </div>
      </div>
    </header>
  );
}

const rect = (left: number, width: number): DOMRect =>
  ({
    left,
    right: left + width,
    width,
    height: 44,
    top: 0,
    bottom: 44,
    x: left,
    y: 0,
    toJSON: () => ({}),
  }) as DOMRect;

const ROOT_FONT = "16px";

describe("useStageLabelFit", () => {
  let fitsFrom = 0;
  let hostWidth = 800;
  let nameRoom = 200;
  let passes = 0;
  let fixedList = false;
  let titleDrawn = true;

  const stepOf = (host: HTMLElement | null): number => {
    const labels = host?.dataset.stageLabels;
    const trim = host?.dataset.headerTrim ?? "";
    return STAGE_LABEL_STEPS.findIndex(
      (step) => step.labels === labels && step.trim === trim,
    );
  };

  beforeEach(() => {
    fitsFrom = 0;
    hostWidth = 800;
    nameRoom = 200;
    passes = 0;
    fixedList = false;
    titleDrawn = true;
    document.documentElement.dataset.shell = "tablet";
    vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(
      function measured(this: Element) {
        const host = this.closest<HTMLElement>(".sys-app-header-host");
        const crowded = stepOf(host) < fitsFrom;
        if (this.classList.contains("sys-app-header-host")) {
          return rect(0, hostWidth);
        }
        if (this.classList.contains("sys-app-header")) {
          passes += 1;
          return rect(0, hostWidth);
        }
        if (this.classList.contains("sys-header-left")) return rect(16, 200);
        if (this.classList.contains("sys-header-stages")) {
          const labels = host?.dataset.stageLabels;
          if (fixedList || labels === "all" || !labels) return rect(240, 300);
          return rect(240, labels === "active" ? 270 : 285);
        }
        if (this.classList.contains("sys-header-title")) {
          return rect(16, titleDrawn ? 200 : 1);
        }
        if (this.parentElement?.classList.contains("sys-header-right")) {
          return rect(crowded ? 500 : 560, 80);
        }
        if (this.parentElement?.classList.contains("sys-header-left")) {
          return rect(16, 200);
        }
        return rect(0, 0);
      },
    );
    vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(
      function scrollWidth(this: HTMLElement) {
        return this.classList.contains("sys-header-title") ? 300 : 800;
      },
    );
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
      function clientWidth(this: HTMLElement) {
        if (this.classList.contains("sys-header-title")) return nameRoom;
        return 800;
      },
    );
    stubResizeObserver();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    delete document.documentElement.dataset.shell;
    document.documentElement.style.fontSize = "";
  });

  const hostOf = (container: HTMLElement) =>
    container.querySelector<HTMLElement>(".sys-app-header-host");

  it("sets nothing without a tablet or desktop shell", () => {
    delete document.documentElement.dataset.shell;
    const bare = render(<Header />);
    expect(hostOf(bare.container)?.dataset.stageLabels).toBeUndefined();
    bare.unmount();
    document.documentElement.dataset.shell = "phone";
    const phone = render(<Header />);
    expect(hostOf(phone.container)?.dataset.stageLabels).toBeUndefined();
    expect(hostOf(phone.container)?.dataset.headerTrim).toBeUndefined();
  });

  it("shows every label with nothing trimmed when the header has room", () => {
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBeUndefined();
  });

  it.each(STAGE_LABEL_STEPS.map((step, index) => [index, step] as const))(
    "settles on the first step that fits: step %i",
    (index, step) => {
      fitsFrom = index;
      const { container } = render(<Header />);
      expect(hostOf(container)?.dataset.stageLabels).toBe(step.labels);
      expect(hostOf(container)?.dataset.headerTrim ?? "").toBe(step.trim);
    },
  );

  it("keeps the last step when nothing fits", () => {
    fitsFrom = 99;
    const { container } = render(<Header />);
    const last = STAGE_LABEL_STEPS.at(-1);
    expect(hostOf(container)?.dataset.stageLabels).toBe(last?.labels);
    expect(hostOf(container)?.dataset.headerTrim).toBe(last?.trim);
  });

  it("skips steps that hide labels without freeing any width", () => {
    fixedList = true;
    fitsFrom = 4;
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBe(
      "lean tight save people",
    );
  });

  it("never lands on a label-hiding step when none frees width", () => {
    fixedList = true;
    fitsFrom = 99;
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBe(
      "lean tight save people more",
    );
  });

  it("counts a name that is hidden by design as fitting", () => {
    titleDrawn = false;
    nameRoom = 1;
    vi.spyOn(window, "getComputedStyle").mockImplementation(
      (el) =>
        ({
          position: el.classList.contains("sys-header-title")
            ? "absolute"
            : "static",
          fontSize: ROOT_FONT,
        }) as CSSStyleDeclaration,
    );
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBeUndefined();
  });

  it("keeps the first step that fits when no step gives the name its floor", () => {
    nameRoom = NAME_FLOOR_REM * 16 - 10;
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBeUndefined();
  });

  it("moves on to a step that gives the name its floor", () => {
    nameRoom = NAME_FLOOR_REM * 16 - 10;
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
      function clientWidth(this: HTMLElement) {
        if (!this.classList.contains("sys-header-title")) return 800;
        const trim = this.closest<HTMLElement>(".sys-app-header-host")?.dataset
          .headerTrim;
        return trim?.includes("people") ? 200 : nameRoom;
      },
    );
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    expect(hostOf(container)?.dataset.headerTrim).toBe(
      "lean tight save people",
    );
  });

  it("measures the name floor in the root font size", () => {
    nameRoom = 94;
    vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(
      function clientWidth(this: HTMLElement) {
        if (!this.classList.contains("sys-header-title")) return 800;
        const trim = this.closest<HTMLElement>(".sys-app-header-host")?.dataset
          .headerTrim;
        return trim?.includes("people") ? 200 : nameRoom;
      },
    );
    const small = render(<Header />);
    expect(hostOf(small.container)?.dataset.headerTrim).toBeUndefined();
    small.unmount();
    document.documentElement.style.fontSize = "32px";
    const large = render(<Header />);
    expect(hostOf(large.container)?.dataset.headerTrim).toBe(
      "lean tight save people",
    );
  });

  it("fits again when the header is resized, and only then", () => {
    fitsFrom = 2;
    const { container } = render(<Header />);
    const host = hostOf(container);
    expect(host?.dataset.headerTrim).toBe("lean tight");
    const settled = passes;
    FakeResizeObserver.all[0]?.fire();
    expect(passes).toBe(settled);
    fitsFrom = 0;
    hostWidth = 1200;
    FakeResizeObserver.all[0]?.fire();
    expect(host?.dataset.stageLabels).toBe("all");
    expect(host?.dataset.headerTrim).toBeUndefined();
  });

  it("clears what it set when the shell becomes the phone's", () => {
    const { container } = render(<Header />);
    expect(hostOf(container)?.dataset.stageLabels).toBe("all");
    document.documentElement.dataset.shell = "phone";
    hostWidth = 700;
    FakeResizeObserver.all[0]?.fire();
    expect(hostOf(container)?.dataset.stageLabels).toBeUndefined();
  });
});

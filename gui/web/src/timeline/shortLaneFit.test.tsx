import { act, render } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { fitDrawnLaneHeight, useShortLaneRefit } from "./shortLaneFit";
import { shortTouchFit } from "./timelineMetrics";

function Lanes({ refit }: { refit: () => void }) {
  const scroller = useRef<HTMLDivElement>(null);
  useShortLaneRefit(scroller, refit);
  return (
    <div className="edit-workspace edit-workspace--side">
      <div ref={scroller} />
      <input aria-label="Find" />
    </div>
  );
}

describe("useShortLaneRefit", () => {
  afterEach(() => vi.useRealTimers());

  it("refits when a field loses focus in a workspace that became stacked after mount", () => {
    vi.useFakeTimers();
    const refit = vi.fn();
    const view = render(<Lanes refit={refit} />);
    view.container.firstElementChild!.className =
      "edit-workspace edit-workspace--stacked";
    const field = view.getByRole("textbox");
    act(() => {
      field.focus();
      field.blur();
      vi.runAllTimers();
    });
    expect(refit).toHaveBeenCalledTimes(1);
  });
});

describe("fitDrawnLaneHeight under a folded stacked Script", () => {
  function mount(stageHeight: number, script = true, rootPx = 16) {
    document.body.innerHTML = `
      <div class="stage-frame" data-folded><div class="stage-frame-body">
        <div class="edit-workspace edit-workspace--stacked">
          <div class="edit-timeline-col"><div class="timeline-scroll">
            <div class="lane-row"></div><div class="lane-row"></div>
            <div class="plus-menu"></div></div></div>
          ${script ? '<section class="edit-script"></section>' : ""}</div></div></div>`;
    document.documentElement.setAttribute("data-frame-short", "");
    const column = document.querySelector<HTMLElement>(".edit-timeline-col")!;
    const stacked = document.querySelector(".edit-workspace")!;
    Object.defineProperty(stacked, "clientHeight", { value: stageHeight });
    column.getBoundingClientRect = () => ({ top: 45 }) as DOMRect;
    document.querySelector(".lane-row")!.getBoundingClientRect = () =>
      ({ top: 97 }) as DOMRect;
    Object.defineProperty(
      document.querySelector(".plus-menu"),
      "offsetHeight",
      { value: 36 },
    );
    fitDrawnLaneHeight(
      document.querySelector<HTMLElement>(".timeline-scroll"),
      {
        mode: "fixed",
        fixedPx: 72,
        fit: shortTouchFit(rootPx),
        trackCount: 2,
        markerLaneHeightPx: 28,
      },
      stageHeight,
    );
    return column.style.maxBlockSize;
  }

  afterEach(() => {
    document.body.replaceChildren();
    document.documentElement.removeAttribute("data-frame-short");
  });

  it.each([
    ["keeps the Script at 175% text", 28, false],
    ["hides the Script at 200% text", 32, true],
  ])("%s when large text leaves nothing to shrink", (_name, rootPx, yields) => {
    document.documentElement.style.fontSize = `${rootPx}px`;
    mount(300, true, rootPx);
    document.documentElement.style.fontSize = "";
    expect(useDawStore.getState().scriptYields).toBe(yields);
  });

  it("counts the unmounted Script at its stylesheet minimum", () => {
    const style = document.createElement("style");
    style.textContent = ".edit-script { min-block-size: 80px }";
    document.head.append(style);
    document.documentElement.style.fontSize = "32px";
    mount(300, false, 32);
    document.documentElement.style.fontSize = "";
    style.remove();
    expect(useDawStore.getState().scriptYields).toBe(false);
    expect(document.querySelector(".edit-script")).toBeNull();
  });

  it("ends the column at the lanes when that is what gives the Script a line", () => {
    expect(mount(300)).toBe("196px");
  });

  it.each([
    ["the Script has a line beside the + row", 320],
    ["the lanes alone leave no line", 260],
  ])("leaves the column alone when %s", (_name, height) => {
    expect(mount(height)).toBe("");
  });
});

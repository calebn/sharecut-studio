import { act, render } from "@testing-library/react";
import { useRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useShortLaneRefit } from "./shortLaneFit";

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

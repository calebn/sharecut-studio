import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { TimelineRuler } from "./TimelineRuler";

vi.mock("./useSessionBands", () => ({
  useSessionBands: () => [
    {
      sessionId: "s1",
      number: 1,
      label: "S1",
      title: "Session 1",
      start: 1,
      end: 4,
      clipIds: ["c1"],
      primary: { id: "c1", trackId: "host" },
    },
  ],
}));

function renderRuler(onFit: () => void) {
  return render(
    <TimelineRuler
      canvasWidthPx={360}
      viewportPx={360}
      sessionSec={9}
      zoomPxPerSec={40}
      fixedPlayhead={false}
      onSeek={vi.fn()}
      onFit={onFit}
    />,
  );
}

describe("TimelineRuler session pills", () => {
  it("does not fit on a double-click on a session pill", () => {
    const onFit = vi.fn();
    renderRuler(onFit);
    fireEvent.doubleClick(
      screen.getByRole("button", { name: /Session 1.*select its clips/ }),
    );
    expect(onFit).not.toHaveBeenCalled();
  });

  it("still fits on a double-click on the ruler beside the pills", () => {
    const onFit = vi.fn();
    renderRuler(onFit);
    fireEvent.doubleClick(
      screen.getByRole("slider", { name: "Timeline position" }),
    );
    expect(onFit).toHaveBeenCalledTimes(1);
  });
});

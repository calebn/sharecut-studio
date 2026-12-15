import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useWaveformSnapTicks } from "../hooks/useWaveformSnapTicks";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { minimalProject, pendingEditView } from "../test/fixtures";
import { PendingEditOverlay } from "./PendingEditOverlay";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  updatePendingEdit: vi.fn(async () => undefined),
}));
vi.mock("../hooks/useWaveformSnapTicks", () => ({
  useWaveformSnapTicks: vi.fn(() => ({
    ticks: [],
    resolveTicks: vi.fn(async () => []),
  })),
}));

function Harness() {
  useDawKeymapListener();
  return null;
}

const edit = pendingEditView({
  id: "cut_1",
  track_id: "host",
  track_ids: ["host"],
  timeline_start: 2,
  timeline_end: 3,
  timeline_spans: [{ start: 2, end: 3 }],
});

function mount(selectedId: string | null = edit.id) {
  clearRegisteredCommands();
  registerDawCommands();
  vi.mocked(useWaveformSnapTicks).mockReturnValue({
    ticks: [],
    resolveTicks: vi.fn(async () => []),
  } as never);
  useDawStore
    .getState()
    .hydrate("/tmp/p.json", minimalProject({ pending_edits: [edit] }));
  useDawStore.setState({ stage: "review" });
  const view = render(
    <>
      <Harness />
      <PendingEditOverlay
        edits={[edit]}
        trackId="host"
        zoomPxPerSec={20}
        timelineWidthPx={1000}
        selectedId={selectedId}
        onSelect={vi.fn()}
      />
    </>,
  );
  const body = view.container.querySelector(
    "button.pending-hit",
  ) as HTMLElement;
  const start = view.container.querySelector(
    "button.pending-handle.start",
  ) as HTMLElement;
  const end = view.container.querySelector(
    "button.pending-handle.end",
  ) as HTMLElement;
  return { body, start, end };
}

describe("PendingEditOverlay keyboard stops", () => {
  beforeEach(() => {
    HTMLElement.prototype.setPointerCapture = vi.fn();
  });

  it("takes both edge handles out of the Tab order", () => {
    const { start, end } = mount();
    expect(start).toHaveAttribute("tabindex", "-1");
    expect(end).toHaveAttribute("tabindex", "-1");
  });

  it("names the edges briefly and keeps the instructions in aria-description", () => {
    const { start, end } = mount();
    expect(start).toHaveAccessibleName("Start edge");
    expect(end).toHaveAccessibleName("End edge");
    for (const handle of [start, end]) {
      expect(handle.getAttribute("aria-description") ?? "").toMatch(
        /inspector/i,
      );
    }
  });

  it("keeps the suggestion body a plain button for the lane to rove", () => {
    const { body } = mount();
    expect(screen.getByRole("button", { name: /^Suggested cut/ })).toBe(body);
    expect(body).not.toHaveAttribute("tabindex", "-1");
  });

  it("reaches the edges with ] on a suggestion that is not selected", () => {
    const { body, start, end } = mount(null);
    body.focus();
    fireEvent.keyDown(body, { key: "]" });
    expect(start).toHaveFocus();
    fireEvent.keyDown(start, { key: "]" });
    expect(end).toHaveFocus();
  });

  it("moves focus to the edges with ] and back with [", () => {
    const { body, start, end } = mount();
    body.focus();
    fireEvent.keyDown(body, { key: "]" });
    expect(start).toHaveFocus();
    fireEvent.keyDown(start, { key: "]" });
    expect(end).toHaveFocus();
    fireEvent.keyDown(end, { key: "[" });
    expect(start).toHaveFocus();
  });

  it("returns focus to the suggestion with Escape from an edge", () => {
    const { body, start } = mount();
    body.focus();
    fireEvent.keyDown(body, { key: "]" });
    expect(start).toHaveFocus();
    fireEvent.keyDown(start, { key: "Escape" });
    expect(body).toHaveFocus();
  });

  it("keeps Left and Right as playhead nudges on the suggestion", () => {
    const { body } = mount();
    body.focus();
    const before = useDawStore.getState().playheadSec;
    fireEvent.keyDown(body, { key: "ArrowRight" });
    expect(useDawStore.getState().playheadSec).toBeGreaterThan(before);
    expect(body).toHaveFocus();
  });
});

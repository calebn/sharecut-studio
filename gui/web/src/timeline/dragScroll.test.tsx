import { fireEvent, render } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import { ClipBlock } from "./ClipBlock";

const clip = clipRow({
  id: "c1",
  track_id: "host",
  source_start: 2,
  source_end: 6,
  timeline_start: 2,
  timeline_end: 6,
  source_duration_sec: 40,
});
let scrolled = 0;
const onMoveCommit = vi.fn();

beforeEach(() => {
  scrolled = 0;
  clearRegisteredCommands();
  registerDawCommands();
  onMoveCommit.mockReset();
  useDawStore.getState().hydrate(
    "/tmp/ep",
    minimalProject({
      tracks: [sampleTrack({ id: "host", duration_sec: 40 })],
      clips: { tracks: { host: [clip] }, clip_count: 1 },
    }),
  );
  view = render(lanes(50));
  const lane = view.container.querySelector<HTMLElement>(".lane-inner")!;
  lane.getBoundingClientRect = () => new DOMRect(-scrolled, 0, 5000, 80);
});

let view: ReturnType<typeof render>;
function lanes(zoomPxPerSec: number) {
  return (
    <div className="lane-inner">
      <ClipBlock
        clip={clip}
        trackId="host"
        {...{ role: "dialogue" }}
        zoomPxPerSec={zoomPxPerSec}
        color="red"
        selected
        mediaRef="track:host"
        nextClip={null}
        neighborSourceLo={0}
        neighborSourceHi={40}
        rollPreview={null}
        onSelect={vi.fn()}
        onSelectClip={vi.fn()}
        onMovePreview={vi.fn()}
        onMoveCancel={vi.fn()}
        onMoveCommit={onMoveCommit}
        canMove
      />
    </div>
  );
}

it("a clip stays under the pointer when the lanes scroll during its drag", () => {
  const hit = document.querySelector<HTMLElement>(".clip-hit")!;
  fireEvent.pointerDown(hit, { clientX: 150, clientY: 10, pointerId: 3 });
  fireEvent.pointerMove(hit, { clientX: 170, clientY: 10, pointerId: 3 });
  scrolled = 500; // 10 seconds at this zoom
  fireEvent.pointerUp(hit, { clientX: 200, clientY: 10, pointerId: 3 });
  expect(onMoveCommit.mock.calls[0]?.[1].deltaSec).toBeCloseTo(11, 6);
});

it("a trimmed edge stays under the pointer when the lanes scroll", () => {
  const edge = document.querySelector<HTMLElement>("button.trim-handle.out")!;
  const block = document.querySelector<HTMLElement>(".clip-block")!;
  fireEvent.pointerDown(edge, { clientX: 300, pointerId: 4 });
  fireEvent.pointerMove(edge, { clientX: 290, pointerId: 4 });
  scrolled = -50;
  fireEvent.pointerMove(edge, { clientX: 289, pointerId: 4 });
  // 4 seconds at 50 px, and 61 px further in.
  expect(Number.parseFloat(block.style.width)).toBeCloseTo(139, 0);
});

it("a clip stays under the pointer when the timeline is zoomed during its drag", () => {
  const hit = document.querySelector<HTMLElement>(".clip-hit")!;
  fireEvent.pointerDown(hit, { clientX: 150, clientY: 10, pointerId: 3 });
  fireEvent.pointerMove(hit, { clientX: 160, clientY: 10, pointerId: 3 });
  // Twice as close, with the 3.2 seconds under the pointer kept there.
  scrolled = 160;
  view.rerender(lanes(100));
  fireEvent.pointerUp(hit, { clientX: 160, clientY: 10, pointerId: 3 });
  expect(onMoveCommit.mock.calls[0]?.[1].deltaSec).toBeCloseTo(0.2, 6);
});

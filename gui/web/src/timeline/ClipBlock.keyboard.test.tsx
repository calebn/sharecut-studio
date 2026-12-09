import { fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { ClipBlock } from "./ClipBlock";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  trimClipEdge: vi.fn(async () => ({ queued: false, asked: false })),
  setClipFade: vi.fn(async () => ({ queued: false, undo: null })),
  loadWaveformSnap: vi.fn(async () => ({ ticks: [] })),
}));
vi.mock("./WaveformLayer", () => ({ WaveformLayer: () => null }));

const clip: ClipRow = {
  id: "c1",
  track_id: "host",
  source_start: 0,
  source_end: 2,
  timeline_start: 0,
  timeline_end: 2,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  source_id: null,
  recording_key: null,
  source_duration_sec: 10,
};

function Harness() {
  useDawKeymapListener();
  return null;
}

const base = {
  clip,
  trackId: "host",
  role: "dialogue",
  zoomPxPerSec: 50,
  color: "var(--color-clip-dialogue-0)",
  selected: true,
  mediaRef: "track:host",
  nextClip: null,
  neighborSourceLo: 0,
  neighborSourceHi: 10,
  rollPreview: null,
  onSelect: vi.fn(),
  onSelectClip: vi.fn(),
  onMovePreview: vi.fn(),
  onMoveCommit: vi.fn(),
  onMoveCancel: vi.fn(),
} as const;

const HANDLE_SELECTORS = [
  "button.trim-handle.in",
  "button.fade-corner.in",
  "button.fade-corner.out",
  "button.trim-handle.out",
] as const;

function mount() {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate(
    "/tmp/clip-keyboard.project.json",
    minimalProject({
      tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
      clips: { tracks: { host: [clip] }, clip_count: 1 },
    }),
  );
  const view = render(
    <>
      <Harness />
      <ClipBlock {...base} />
    </>,
  );
  const hit = view.container.querySelector("button.clip-hit") as HTMLElement;
  const handles = HANDLE_SELECTORS.map(
    (selector) => view.container.querySelector(selector) as HTMLElement,
  );
  return { hit, handles };
}

describe("ClipBlock keyboard stops", () => {
  beforeEach(() => {
    HTMLElement.prototype.setPointerCapture = vi.fn();
  });

  it("takes every fade and trim handle out of the Tab order", () => {
    const { handles } = mount();
    for (const handle of handles) {
      expect(handle).not.toBeNull();
      expect(handle).toHaveAttribute("tabindex", "-1");
    }
  });

  it("gives handles short names with the instructions in aria-description", () => {
    const { handles } = mount();
    const names = handles.map((h) => h.getAttribute("aria-label") ?? "");
    expect(names).toEqual([
      "Trim start",
      "Fade in, 0 ms",
      "Fade out, 0 ms",
      "Trim end",
    ]);
    for (const handle of handles) {
      expect((handle.getAttribute("aria-label") ?? "").length).toBeLessThan(40);
      expect(handle.getAttribute("aria-description") ?? "").toMatch(
        /arrow keys/i,
      );
    }
  });

  it("moves focus through the handles with ] and back with [", () => {
    const { hit, handles } = mount();
    hit.focus();
    for (const handle of handles) {
      fireEvent.keyDown(document.activeElement as HTMLElement, { key: "]" });
      expect(handle).toHaveFocus();
    }
    for (const handle of [...handles].reverse().slice(1)) {
      fireEvent.keyDown(document.activeElement as HTMLElement, { key: "[" });
      expect(handle).toHaveFocus();
    }
  });

  it("starts [ from the last handle and ] from the first", () => {
    const { hit, handles } = mount();
    hit.focus();
    fireEvent.keyDown(hit, { key: "[" });
    expect(handles[3]).toHaveFocus();
  });

  it("returns focus to the clip with Escape from a handle", () => {
    const { hit, handles } = mount();
    hit.focus();
    fireEvent.keyDown(hit, { key: "]" });
    expect(handles[0]).toHaveFocus();
    fireEvent.keyDown(handles[0] as HTMLElement, { key: "Escape" });
    expect(hit).toHaveFocus();
  });

  it("keeps Left and Right as playhead nudges on the clip", () => {
    const { hit } = mount();
    hit.focus();
    const before = useDawStore.getState().playheadSec;
    fireEvent.keyDown(hit, { key: "ArrowRight" });
    expect(useDawStore.getState().playheadSec).toBeGreaterThan(before);
    expect(hit).toHaveFocus();
  });

  it("moves focus from a handle to the clip when the clip is clicked", () => {
    const { hit, handles } = mount();
    (handles[0] as HTMLElement).focus();
    fireEvent.click(hit);
    expect(hit).toHaveFocus();
  });
});

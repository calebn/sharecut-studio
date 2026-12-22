import { render } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { clipRow } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { ClipBlock } from "./ClipBlock";

vi.mock("./WaveformLayer", () => ({ WaveformLayer: () => null }));

const props = {
  trackId: "host",
  role: "dialogue",
  color: "var(--color-clip-dialogue-0)",
  selected: false,
  mediaRef: "track:host",
  trackSpeaker: "reference",
  neighborSourceLo: 0,
  neighborSourceHi: 100,
  rollPreview: null,
  onSelect: vi.fn(),
  onSelectClip: vi.fn(),
  onMovePreview: vi.fn(),
  onMoveCommit: vi.fn(),
  onMoveCancel: vi.fn(),
} as const;

const left: ClipRow = clipRow({
  id: "left",
  track_id: "host",
  source_end: 0.6,
  timeline_end: 0.6,
});
const right: ClipRow = clipRow({
  id: "right",
  track_id: "host",
  source_start: 1,
  source_end: 60,
  timeline_start: 0.6,
  timeline_end: 59.6,
  join_left_clip_id: "left",
  join_in_mode: "cut",
});

const labelOf = (container: HTMLElement) =>
  container.querySelector(".clip-label")?.textContent ?? null;

describe("clip label beside a seam", () => {
  it("drops a label the narrow piece cannot hold instead of showing a stub next to the seam", () => {
    const { container } = render(
      <ClipBlock {...props} clip={left} nextClip={right} zoomPxPerSec={50} />,
    );
    expect(labelOf(container)).toBeNull();
  });

  it("keeps the label on the piece after the seam when it fits", () => {
    const { container } = render(
      <ClipBlock {...props} clip={right} nextClip={null} zoomPxPerSec={50} />,
    );
    expect(labelOf(container)).toContain("reference");
  });

  it("keeps the speaker's name when only the name fits", () => {
    const { container } = render(
      <ClipBlock {...props} clip={right} nextClip={null} zoomPxPerSec={1.7} />,
    );
    expect(labelOf(container)).toBe("reference");
  });

  it("drops the label when large text makes it too wide for the piece", () => {
    const at = () =>
      render(
        <ClipBlock
          {...props}
          clip={right}
          nextClip={null}
          zoomPxPerSec={2.5}
        />,
      );
    const normal = at();
    expect(labelOf(normal.container)).toContain("reference");
    normal.unmount();
    document.documentElement.style.fontSize = "32px";
    try {
      expect(labelOf(at().container)).toBeNull();
    } finally {
      document.documentElement.style.fontSize = "";
    }
  });

  it("keeps a narrow label on a clip with no seam", () => {
    const { container } = render(
      <ClipBlock {...props} clip={left} nextClip={null} zoomPxPerSec={50} />,
    );
    expect(labelOf(container)).toBe("reference");
  });
});

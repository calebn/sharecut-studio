import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { clipRow, minimalProject, sampleTrack } from "../../test/fixtures";
import type { ClipRow } from "../../types/project";
import { ClipSourceMiniMap } from "./ClipSourceMiniMap";
import { SectionsBody } from "./SectionsBody";
import { sourceMiniMapMetrics } from "./sourceMiniMapMetrics";

afterEach(cleanup);

function makeClip(overrides: Partial<ClipRow> = {}): ClipRow {
  return clipRow({
    id: "c1",
    track_id: "host",
    source_start: 1,
    source_end: 3,
    timeline_start: 0,
    timeline_end: 2,
    source_duration_sec: 10,
    ...overrides,
  });
}

describe("sourceMiniMapMetrics", () => {
  it("computes percentages and range label inside source_duration_sec", () => {
    const m = sourceMiniMapMetrics(makeClip());
    expect(m).toEqual({
      startSec: 1,
      endSec: 3,
      durationSec: 10,
      leftPct: 10,
      widthPct: 20,
      percentUsed: 20,
      rangeText: "1–3 s of 10 s (20%)",
      summary: "Used source: 1 to 3 s of 10 s (20%)",
    });
  });

  it("clamps bounds into [0, source_duration_sec] and handles fractional seconds", () => {
    const m = sourceMiniMapMetrics(
      makeClip({
        source_start: -2,
        source_end: 25,
        source_duration_sec: 18,
      }),
    );
    expect(m).toMatchObject({
      startSec: 0,
      endSec: 18,
      leftPct: 0,
      widthPct: 100,
      percentUsed: 100,
    });

    const fractional = sourceMiniMapMetrics(
      makeClip({
        source_start: 0,
        source_end: 0.4,
        source_duration_sec: 18,
      }),
    );
    expect(fractional).toMatchObject({
      percentUsed: 2,
      rangeText: "0–0.4 s of 18 s (2%)",
    });
  });

  it("returns null when source duration is missing or non-positive", () => {
    expect(
      sourceMiniMapMetrics(makeClip({ source_duration_sec: null })),
    ).toBeNull();
    expect(
      sourceMiniMapMetrics(makeClip({ source_duration_sec: 0 })),
    ).toBeNull();
    expect(
      sourceMiniMapMetrics(makeClip({ source_duration_sec: -5 })),
    ).toBeNull();
    expect(
      sourceMiniMapMetrics(makeClip({ source_duration_sec: Number.NaN })),
    ).toBeNull();
  });
});

describe("ClipSourceMiniMap", () => {
  it("renders nothing when source_duration_sec is null", () => {
    const { container } = render(
      <ClipSourceMiniMap clip={makeClip({ source_duration_sec: null })} />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("renders the highlighted slice and accessible summary cleanly", async () => {
    const { container } = render(<ClipSourceMiniMap clip={makeClip()} />);
    const map = screen.getByRole("img", {
      name: "Used source: 1 to 3 s of 10 s (20%)",
    });
    expect(map).toBeVisible();
    expect(screen.getByText("Used source")).toBeVisible();
    expect(screen.getByText("1–3 s of 10 s (20%)")).toBeVisible();
    const slice = container.querySelector(
      ".clip-source-minimap-used",
    ) as HTMLElement;
    expect(slice.style.left).toBe("10%");
    expect(slice.style.width).toBe("20%");
    await expectNoA11yViolations(container);
  });

  it("sits right after Source end in the clip inspector for hosts and viewers", async () => {
    const clip = makeClip({ source_start: 2, source_end: 6 });
    useDawStore.getState().hydrate(
      "/tmp/ep.json",
      minimalProject({
        tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
        clips: { tracks: { host: [clip] }, clip_count: 1 },
      }),
    );
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
      timelineDragging: false,
      joinMutationInFlight: false,
    });
    const { container, rerender } = render(<SectionsBody withRange={false} />);
    const sourceEndRow = screen
      .getByRole("spinbutton", { name: "Source end" })
      .closest(".sys-inspector-row");
    const miniMapRow = screen
      .getByRole("img", { name: "Used source: 2 to 6 s of 10 s (40%)" })
      .closest(".sys-inspector-row");
    const fadeInRow = screen
      .getByRole("spinbutton", { name: "Fade in" })
      .closest(".sys-inspector-row");
    expect(sourceEndRow?.nextElementSibling).toBe(miniMapRow);
    expect(miniMapRow?.nextElementSibling).toBe(fadeInRow);
    await expectNoA11yViolations(container);

    useDawStore.setState({
      projectPath: "share:ep",
      guestMode: "viewer",
      shareCapabilities: ["view"],
    });
    rerender(<SectionsBody withRange={false} />);
    expect(
      screen.getByRole("img", { name: "Used source: 2 to 6 s of 10 s (40%)" }),
    ).toBeVisible();
    await expectNoA11yViolations(container);
  });
});

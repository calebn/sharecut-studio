import { render } from "@testing-library/react";
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { appliedEditRecord, clipRow } from "../test/fixtures";
import { AppliedEditOverlay } from "./AppliedEditOverlay";
import { type AppliedTick, visibleAppliedTicks } from "./appliedEditTicks";

describe("AppliedEditOverlay", () => {
  const clips = [
    clipRow({
      id: "c1",
      source_start: 0,
      source_end: 2,
      timeline_start: 0,
      timeline_end: 2,
    }),
    clipRow({
      id: "c2",
      source_start: 3,
      source_end: 5,
      timeline_start: 2,
      timeline_end: 4,
    }),
  ];

  it("positions mute ticks by the projected timeline second, no inline width", () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "mute",
            operation: "approve_edits",
            source_start: 0.5,
            source_end: 1,
            params: { mute: true },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    const layer = container.querySelector(".applied-edit-layer");
    expect(layer).not.toBeNull();
    expect(layer).toHaveAttribute("aria-hidden", "true");
    const ticks = container.querySelectorAll<HTMLElement>(
      ".applied-tick--mute",
    );
    expect(ticks).toHaveLength(2);
    expect(ticks[0]?.style.width).toBe("");
    expect(ticks[0]?.style.left).toBe("10px");
  });

  it("draws no tick for a cut, which is a Seam diamond", () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "ripple",
            operation: "ripple_delete",
            timeline_start: 40,
            timeline_end: 50,
            source_start: null,
            source_end: null,
            params: { per_track_source: { "mira-voice": [2, 3] } },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    expect(container.querySelector(".applied-edit-layer")).toBeNull();
    expect(container.querySelectorAll(".applied-tick")).toHaveLength(0);
  });

  it("filters other tracks and unmapped records, and renders no layer when empty", () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({ id: "other", track_ids: ["ari-voice"] }),
          appliedEditRecord({
            id: "no-source",
            operation: "ripple_delete",
            source_start: null,
            source_end: null,
            params: {},
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    expect(container.querySelector(".applied-edit-layer")).toBeNull();
    expect(container.querySelectorAll(".applied-tick")).toHaveLength(0);
  });

  it("carries no hover title, since the layer never receives pointer events", () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "mute",
            operation: "approve_edits",
            source_start: 0.5,
            source_end: 1,
            params: { mute: true },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    const tick = container.querySelector(".applied-tick");
    expect(tick).not.toBeNull();
    expect(tick).not.toHaveAttribute("data-tip");
  });

  it("keeps ticks decorative: no focus stop and no button role", () => {
    const { container, queryByRole } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "mute",
            operation: "approve_edits",
            source_start: 0.5,
            source_end: 1,
            params: { mute: true },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    const tick = container.querySelector<HTMLElement>(".applied-tick");
    expect(tick).not.toHaveAttribute("tabindex");
    expect(queryByRole("button")).toBeNull();
  });

  it("has no axe violations with a mute tick", async () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "mute",
            operation: "approve_edits",
            source_start: 0.5,
            source_end: 1,
            params: { mute: true },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    expect(container.querySelector(".applied-tick")).not.toBeNull();
    await expectNoA11yViolations(container);
  });

  it("omits ticks for individually restorable mutes rendered by AppliedMuteLayer", () => {
    const { container } = render(
      <AppliedEditOverlay
        records={[
          appliedEditRecord({
            id: "mute-ready",
            operation: "approve_edits",
            source_start: 0.5,
            source_end: 1,
            params: { mute: true },
            restore: { state: "ready" },
          }),
          appliedEditRecord({
            id: "mute-blocked",
            operation: "approve_edits",
            source_start: 1.2,
            source_end: 1.8,
            params: { mute: true },
            restore: {
              state: "blocked",
              code: "overlapped_by_later",
              message: "Blocked",
              blocked_by: ["x"],
            },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
      />,
    );
    expect(container.querySelector(".applied-edit-layer")).toBeNull();
    expect(container.querySelectorAll(".applied-tick")).toHaveLength(0);
  });

  it("virtualizes ticks to the active viewWindow and renders null when all ticks are offscreen", () => {
    const records = [
      appliedEditRecord({
        id: "left",
        operation: "approve_edits",
        source_start: 0.5,
        source_end: 1,
        params: { mute: true },
      }),
      appliedEditRecord({
        id: "right",
        operation: "approve_edits",
        source_start: 3.5,
        source_end: 4,
        params: { mute: true },
      }),
    ];
    // left -> timeline 0.5..1 (10px..20px), right -> timeline 2.5..3 (50px..60px)
    const { container, rerender } = render(
      <AppliedEditOverlay
        records={records}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        viewWindow={{ leftPx: 45, rightPx: 70 }}
      />,
    );
    const ticks = container.querySelectorAll<HTMLElement>(".applied-tick");
    expect(ticks).toHaveLength(2);
    expect([...ticks].map((el) => el.style.left)).toEqual(["50px", "60px"]);

    rerender(
      <AppliedEditOverlay
        records={records}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        viewWindow={{ leftPx: 100, rightPx: 200 }}
      />,
    );
    expect(container.querySelector(".applied-edit-layer")).toBeNull();
    expect(container.querySelectorAll(".applied-tick")).toHaveLength(0);
  });

  it("matches linear filtering across unsorted timestamps, boundary ticks, and inverted windows", async () => {
    await fc.assert(
      fc.property(
        fc.array(
          fc.double({ min: 0, max: 500, noNaN: true, noDefaultInfinity: true }),
          { minLength: 0, maxLength: 80 },
        ),
        fc.constantFrom(1, 7.5, 20, 50),
        fc.double({ min: -10, max: 500, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: -20, max: 200, noNaN: true, noDefaultInfinity: true }),
        (rawSecs, zoom, leftSec, spanSec) => {
          const sortedTicks: AppliedTick[] = [...rawSecs]
            .sort((a, b) => a - b)
            .map((sec, i) => ({
              key: `k-${i}`,
              recordId: `r-${i}`,
              mute: i % 2 === 0,
              sec,
            }));
          const secs = sortedTicks.map((t) => t.sec);
          const viewWindow = {
            leftPx: leftSec * zoom,
            rightPx: (leftSec + spanSec) * zoom,
          };
          const got = visibleAppliedTicks(sortedTicks, secs, zoom, viewWindow);
          const expected = sortedTicks.filter((tick) => {
            const xPx = tick.sec * zoom;
            return xPx >= viewWindow.leftPx && xPx <= viewWindow.rightPx;
          });
          expect(got).toEqual(expected);
        },
      ),
      { numRuns: 200 },
    );
  });
});

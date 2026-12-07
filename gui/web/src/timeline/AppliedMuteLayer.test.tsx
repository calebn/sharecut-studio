import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { appliedEditRecord, clipRow } from "../test/fixtures";
import type { AppliedEditRecord } from "../types/project";
import { AppliedMuteLayer } from "./AppliedMuteLayer";

describe("AppliedMuteLayer", () => {
  const clips = [
    clipRow({
      id: "c1",
      track_id: "mira-voice",
      source_start: 0,
      source_end: 2,
      timeline_start: 0,
      timeline_end: 2,
    }),
    clipRow({
      id: "c2",
      track_id: "mira-voice",
      source_start: 4,
      source_end: 8,
      timeline_start: 2,
      timeline_end: 6,
    }),
  ];

  const restorableMute = (
    id = "m1",
    restore: AppliedEditRecord["restore"] = {
      state: "ready",
    },
  ) =>
    appliedEditRecord({
      id,
      operation: "approve_edits",
      track_ids: ["mira-voice"],
      timeline_start: 5,
      timeline_end: 6,
      source_start: 5,
      source_end: 6,
      reason: "off_speaker",
      params: { mute: true },
      restore,
    });

  it("projects a restorable mute onto post-ripple timeline position with speaker-slash icon, distinct from Seam", () => {
    const onSelect = vi.fn();
    const { container } = render(
      <AppliedMuteLayer
        records={[restorableMute()]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId={null}
        onSelect={onSelect}
      />,
    );

    expect(container.querySelector(".sys-seam")).toBeNull();
    const band = container.querySelector<HTMLElement>(".applied-mute-band");
    expect(band).not.toBeNull();
    // source 5..6 inside c2 (source 4..8 -> timeline 2..6) maps to timeline 3..4 => left 60px, width 20px
    expect(band?.style.left).toBe("60px");
    expect(band?.style.width).toBe("20px");

    const mark = container.querySelector<HTMLElement>(".applied-mute-mark");
    expect(mark?.style.left).toBe("70px");

    const button = screen.getByRole("button", {
      name: /Automatic mute: off_speaker at/,
    });
    expect(button).toHaveAttribute("data-hit-kind", "applied-mute");
    expect(button).toHaveAttribute("data-hit-id", "m1");
    expect(button).toHaveAttribute("aria-pressed", "false");
    expect(button.querySelector("svg")).not.toBeNull();

    fireEvent.click(button);
    expect(onSelect).toHaveBeenCalledWith("m1");
  });

  it("renders blocked automatic mutes as selectable targets", () => {
    const { container } = render(
      <AppliedMuteLayer
        records={[
          restorableMute("m-blocked", {
            state: "blocked",
            code: "overlapped_by_later",
            message: "A later edit mutes or cuts some of the same audio.",
            blocked_by: ["later-1"],
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId="m-blocked"
        onSelect={vi.fn()}
      />,
    );

    const button = screen.getByRole("button");
    expect(button).toHaveAttribute("aria-pressed", "true");
    expect(
      container
        .querySelector(".applied-mute-band")
        ?.getAttribute("data-selected"),
    ).toBe("true");
  });

  it("skips history_only mutes, non-mute edits, other tracks, and unmapped spans", () => {
    const { container } = render(
      <AppliedMuteLayer
        records={[
          restorableMute("m-hist", { state: "history_only" }),
          appliedEditRecord({
            id: "cut-1",
            operation: "ripple_delete",
            track_ids: ["mira-voice"],
            source_start: 5,
            source_end: 6,
            params: {},
            restore: { state: "ready" },
          }),
          restorableMute("m-other"),
        ].map((record, i) =>
          i === 2 ? { ...record, track_ids: ["ari-voice"] } : record,
        )}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId={null}
        onSelect={vi.fn()}
      />,
    );
    expect(container.firstChild).toBeNull();

    const unmapped = render(
      <AppliedMuteLayer
        records={[
          appliedEditRecord({
            id: "m-removed",
            operation: "approve_edits",
            track_ids: ["mira-voice"],
            source_start: 2.5,
            source_end: 3.5,
            params: { mute: true },
            restore: { state: "ready" },
          }),
        ]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId={null}
        onSelect={vi.fn()}
      />,
    );
    expect(unmapped.container.firstChild).toBeNull();
  });

  it("respects viewWindow virtualization while retaining the selected target", () => {
    render(
      <AppliedMuteLayer
        records={[restorableMute("m-offscreen")]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId={null}
        onSelect={vi.fn()}
        viewWindow={{ leftPx: 200, rightPx: 400 }}
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();

    render(
      <AppliedMuteLayer
        records={[restorableMute("m-offscreen")]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId="m-offscreen"
        onSelect={vi.fn()}
        viewWindow={{ leftPx: 200, rightPx: 400 }}
      />,
    );
    expect(screen.getByRole("button")).toHaveAttribute(
      "data-hit-id",
      "m-offscreen",
    );
  });

  it("has no axe violations", async () => {
    const { container } = render(
      <AppliedMuteLayer
        records={[restorableMute()]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId="m1"
        onSelect={vi.fn()}
      />,
    );
    await expectNoA11yViolations(container);
  });

  it("marks the automatic mute as Space-plays", () => {
    render(
      <AppliedMuteLayer
        records={[restorableMute()]}
        clips={clips}
        trackId="mira-voice"
        zoomPxPerSec={20}
        selectedId={null}
        onSelect={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: /Automatic mute: off_speaker at/ }),
    ).toHaveAttribute("data-space-plays");
  });
});

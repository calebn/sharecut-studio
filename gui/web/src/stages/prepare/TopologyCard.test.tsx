import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { TrackTopologyReport } from "../../api";
import { playSpan } from "../../commands/playSpan";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { useDawStore } from "../../state/dawStore";
import { presenceProjectInitial } from "../../state/presenceSlice";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { startSoloSpanPreview } from "./soloSpanPreview";
import { TopologyCards } from "./TopologyCard";
import { buildTopologyCards } from "./topologyModel";

vi.mock("../../commands/pointer", () => ({
  runPointerCommand: vi.fn(),
  executePointerCommand: vi.fn(async () => ({ status: "ok" })),
}));
vi.mock("../../commands/playSpan", () => ({
  playSpan: vi.fn((_s, _e, _p, beforeStart?: () => void) => {
    beforeStart?.();
    useDawStore.getState().setIsPlaying(true);
    return { status: "ok" };
  }),
}));

describe("TopologyCards", () => {
  const tracks = [
    sampleTrack({ id: "t1", label: "Alice", muted: false }),
    sampleTrack({ id: "t2", label: "Bob", muted: false }),
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore
      .getState()
      .hydrate("/tmp/ep/episode.sharecut", minimalProject({ tracks }));
    useDawStore.setState({ soloTracks: { t1: true }, isPlaying: false });
  });

  afterEach(() => {
    cleanup();
    useDawStore.setState(presenceProjectInitial());
  });

  it("renders nothing when cards are empty", () => {
    const { container } = render(<TopologyCards cards={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it("plays and stops preview audio with solo restore and dispatches Replace / Extract / Mute actions cleanly", async () => {
    const report: TrackTopologyReport = {
      schema: "track_topology.v1",
      window: { clock: "timeline", start: 0, end: 25, truncated: false },
      pairs: [],
      findings: [
        {
          kind: "combined_call_recording",
          track_id: "t2",
          peer_id: "t1",
          message:
            "“Bob” also carries Alice's voice at full level, like a combined call recording.",
          actions: [
            {
              id: "replace_with_solo_file",
              label: "Replace with solo file",
              recommended: true,
              tool: "track_set_media_tool",
              note: "Best quality.",
            },
            {
              id: "extract_with_peer",
              label: "Extract automatically using “Alice”",
              recommended: false,
              tool: "debleed_tracks_tool",
              note: "Some bleed may remain.",
            },
          ],
          preview: {
            track_id: "t2",
            clips: [{ voice: "both", start: 6, end: 16 }],
          },
        },
        {
          kind: "duplicate",
          track_id: "t1",
          peer_id: "t2",
          message:
            "“Alice” and “Bob” hold the same mix of both voices, like two copies of one recording.",
          actions: [
            {
              id: "mute_one_copy",
              label: "Mute “Bob”",
              recommended: false,
              tool: "track_set_mute_tool",
              note: null,
            },
          ],
          preview: {
            track_id: "t1",
            clips: [],
          },
        },
      ],
      summary: { pair_count: 1, finding_count: 2 },
    };

    const user = userEvent.setup();
    const { container } = render(
      <TopologyCards cards={buildTopologyCards(report, tracks)} />,
    );

    await expectNoA11yViolations(container);

    // Decision preview starts soloed playback on previewTrackId ("t2"), then restores solo tracks when stopped.
    const listen = screen.getByRole("button", { name: "Listen" });
    await user.click(listen);
    expect(playSpan).toHaveBeenCalledWith(6, 16, 0, expect.any(Function));
    expect(useDawStore.getState().soloTracks).toEqual({ t2: true });
    expect(useDawStore.getState().soloPreview).toBe(true);

    const stop = screen.getByRole("button", { name: "Stop" });
    await user.click(stop);
    expect(useDawStore.getState().isPlaying).toBe(false);
    expect(useDawStore.getState().soloTracks).toEqual({ t1: true });
    expect(useDawStore.getState().soloPreview).toBe(false);

    await user.click(
      screen.getByRole("button", { name: "Replace with solo file" }),
    );
    expect(runPointerCommand).toHaveBeenCalledWith("media.import", {
      trackId: "t2",
    });

    await user.click(
      screen.getByRole("button", {
        name: "Extract automatically using “Alice”",
      }),
    );
    expect(runPointerCommand).toHaveBeenCalledWith("track.extractBleed", {
      trackId: "t2",
      peerId: "t1",
    });

    await user.click(screen.getByRole("button", { name: "Mute “Bob”" }));
    expect(executePointerCommand).toHaveBeenCalledWith("track.muteToggle", {
      trackId: "t2",
    });
  });

  it("disables Mute when peer track is already muted and passes accessibility checks", async () => {
    const cards = buildTopologyCards(
      {
        schema: "track_topology.v1",
        window: { clock: "timeline", start: 0, end: 10, truncated: false },
        pairs: [],
        findings: [
          {
            kind: "duplicate",
            track_id: "t1",
            peer_id: "t2",
            message: "Duplicate.",
            actions: [
              {
                id: "mute_one_copy",
                label: "Mute “Bob”",
                recommended: false,
                tool: "track_set_mute_tool",
                note: null,
              },
            ],
            preview: { track_id: "t1", clips: [] },
          },
        ],
        summary: { pair_count: 1, finding_count: 1 },
      },
      [
        sampleTrack({ id: "t1", label: "Alice", muted: false }),
        sampleTrack({ id: "t2", label: "Bob", muted: true }),
      ],
    );

    const { container } = render(<TopologyCards cards={cards} />);
    const muteBtn = screen.getByRole("button", { name: "Mute “Bob”" });
    expect(muteBtn).toBeDisabled();
    expect(screen.getByText("Bob is already muted.")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("preserves original soloTracks when switching directly from another Prepare preview", async () => {
    const earlierStopped = vi.fn();
    startSoloSpanPreview({
      trackId: "t1",
      start: 0,
      end: 4,
      onStop: earlierStopped,
    });
    expect(useDawStore.getState().soloTracks).toEqual({ t1: true });
    useDawStore.setState({ soloTracks: { t1: true }, isPlaying: true });
    // Restore original map { t1: true } before TopologyCard clicks Listen
    useDawStore.setState({ soloTracks: { t2: false } });
    // Re-seed earlier preview with clean pre-preview soloTracks { t1: true }
    useDawStore.getState().setIsPlaying(false);
    useDawStore.setState({ soloTracks: { t1: true }, isPlaying: false });
    startSoloSpanPreview({
      trackId: "t1",
      start: 0,
      end: 4,
      onStop: earlierStopped,
    });

    const user = userEvent.setup();
    render(
      <TopologyCards
        cards={buildTopologyCards(
          {
            schema: "track_topology.v1",
            window: { clock: "timeline", start: 0, end: 20, truncated: false },
            pairs: [],
            findings: [
              {
                kind: "combined_call_recording",
                track_id: "t2",
                peer_id: "t1",
                message: "Combined.",
                actions: [],
                preview: {
                  track_id: "t2",
                  clips: [{ voice: "both", start: 2, end: 12 }],
                },
              },
            ],
            summary: { pair_count: 1, finding_count: 1 },
          },
          tracks,
        )}
      />,
    );

    await user.click(screen.getByRole("button", { name: "Listen" }));
    expect(earlierStopped).toHaveBeenCalled();
    expect(useDawStore.getState().soloTracks).toEqual({ t2: true });

    await user.click(screen.getByRole("button", { name: "Stop" }));
    expect(useDawStore.getState().soloTracks).toEqual({ t1: true });
    expect(useDawStore.getState().soloPreview).toBe(false);
  });
});

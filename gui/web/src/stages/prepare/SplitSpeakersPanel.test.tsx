import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import type { SplitSpeakersPreviewResult } from "../../utils/speakerSplit";
import {
  type SplitSpeakersEntryProps,
  SplitSpeakersPanel,
} from "./SplitSpeakersPanel";
import { splitDraftSignature } from "./splitSpeakersModel";

const PREVIEW: SplitSpeakersPreviewResult = {
  dry_run: true,
  speakers: ["Ana", "Speaker 2"],
  method: "enroll",
  turns: 3,
  seconds_by_speaker: { Ana: 12, "Speaker 2": 8 },
  crosstalk_sec: 2,
  low_confidence_sec: 3,
  turn_details: [
    {
      start_sec: 0,
      end_sec: 6,
      speakers: ["Ana"],
      confidence: 0.92,
      unsure: false,
      overlapping: false,
      timeline_spans: [{ start_s: 0, end_s: 6 }],
    },
    {
      start_sec: 6,
      end_sec: 9,
      speakers: ["Speaker 2"],
      confidence: 0.35,
      unsure: true,
      overlapping: false,
      timeline_spans: [{ start_s: 6, end_s: 9 }],
    },
    {
      start_sec: 9,
      end_sec: 11,
      speakers: ["Ana", "Speaker 2"],
      confidence: 0.7,
      unsure: false,
      overlapping: true,
      timeline_spans: [{ start_s: 9, end_s: 11 }],
    },
  ],
  voice_clips: [
    {
      speaker: "Ana",
      start_sec: 0,
      end_sec: 5,
      confidence: 0.92,
      timeline_spans: [{ start_s: 0, end_s: 5 }],
    },
    {
      speaker: "Speaker 2",
      start_sec: 6,
      end_sec: 9,
      confidence: 0.35,
      timeline_spans: [{ start_s: 6, end_s: 9 }],
    },
  ],
};

function baseProps(
  over: Partial<SplitSpeakersEntryProps> = {},
): SplitSpeakersEntryProps {
  return {
    tracks: [
      sampleTrack({ id: "t1", label: "Room", duration_sec: 60 }),
      sampleTrack({ id: "t2", label: "Desk", duration_sec: 60 }),
    ],
    open: true,
    activeTrackId: "t1",
    focusRequestCount: 0,
    splitting: {},
    splitFailed: {},
    splitNeeds: {},
    previews: {},
    pipelineBusy: false,
    onSelectTrack: vi.fn(),
    onOpen: vi.fn(),
    onClose: vi.fn(),
    onRun: vi.fn(),
    onCancel: vi.fn(),
    ...over,
  };
}

beforeEach(() => {
  useDawStore.setState({
    project: minimalProject({
      tracks: [sampleTrack({ id: "t1", label: "Room", duration_sec: 60 })],
      clips: {
        tracks: {
          t1: [
            {
              id: "c1",
              track_id: "t1",
              source_start: 0,
              source_end: 60,
              timeline_start: 0,
              timeline_end: 60,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "cut",
              source_id: null,
              source_duration_sec: 60,
              recording_key: null,
            },
          ],
        },
        clip_count: 1,
      },
    }),
    isPlaying: false,
    soloTracks: {},
  });
});

describe("SplitSpeakersPanel", () => {
  it("renders a one-step Analyze entry without guessing a speaker count", async () => {
    const onOpen = vi.fn();
    const { container } = render(
      <SplitSpeakersPanel {...baseProps({ open: false, onOpen })} />,
    );
    await expectNoA11yViolations(container);
    const btn = screen.getByRole("button", { name: "Split speakers" });
    expect(btn).toBeVisible();
    await userEvent.click(btn);
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it("requires user-entered count 2..8 before Find voices can run and accepts optional voice samples", async () => {
    const onRun = vi.fn();
    const { container } = render(
      <SplitSpeakersPanel {...baseProps({ onRun })} />,
    );
    const findBtn = screen.getByRole("button", { name: "Find voices" });
    expect(findBtn).toBeGated();
    expect(findBtn).toHaveAccessibleDescription(/Enter how many people/);

    const countInput = screen.getByLabelText("Number of people");
    expect(countInput).toHaveValue(null);
    await userEvent.type(countInput, "2");
    expect(findBtn).toBeEnabled();

    await userEvent.type(screen.getByLabelText("Voice 1 name"), "Ana");
    await userEvent.type(screen.getByLabelText("Sample from (Ana)"), "0:05");
    await userEvent.type(screen.getByLabelText("Sample to (Ana)"), "0:10");
    await expectNoA11yViolations(container);

    await userEvent.click(findBtn);
    expect(onRun).toHaveBeenCalledWith({
      trackId: "t1",
      speakerCount: 2,
      names: ["Ana", "Speaker 2"],
      enrollment: { Ana: [[5, 10]] },
      mode: "preview",
    });
  });

  it("shows pre-apply turns with confidence, Low confidence / Overlapping speech badges, Hear voice, and Apply", async () => {
    const onRun = vi.fn();
    const sig = splitDraftSignature("t1", 2, ["Ana", "Speaker 2"], {
      Ana: [[5, 10]],
    });
    const { container } = render(
      <SplitSpeakersPanel
        {...baseProps({
          onRun,
          previews: { t1: { result: PREVIEW, signature: sig } },
        })}
      />,
    );
    await userEvent.type(screen.getByLabelText("Number of people"), "2");
    await userEvent.type(screen.getByLabelText("Voice 1 name"), "Ana");
    await userEvent.type(screen.getByLabelText("Sample from (Ana)"), "0:05");
    await userEvent.type(screen.getByLabelText("Sample to (Ana)"), "0:10");

    expect(screen.getByText(/3 turns found/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Hear Ana" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Hear Speaker 2" }),
    ).toBeVisible();

    const list = screen.getByRole("list", { name: "Speaker turns" });
    expect(within(list).getByText("92% confidence")).toBeVisible();
    expect(within(list).getByText("Low confidence")).toBeVisible();
    expect(within(list).getByText("Overlapping speech")).toBeVisible();

    await userEvent.click(
      screen.getByRole("button", { name: "Needs attention (2)" }),
    );
    expect(within(list).queryByText("92% confidence")).toBeNull();
    expect(within(list).getByText("Low confidence")).toBeVisible();

    await expectNoA11yViolations(container);
    await userEvent.click(screen.getByRole("button", { name: "Apply split" }));
    expect(onRun).toHaveBeenLastCalledWith({
      trackId: "t1",
      speakerCount: 2,
      names: ["Ana", "Speaker 2"],
      enrollment: { Ana: [[5, 10]] },
      mode: "apply",
    });
  });

  it("puts a name typed after the preview on its voice, and applies without finding voices again", async () => {
    const onRun = vi.fn();
    const signature = splitDraftSignature("t1", 2, ["Speaker 1", "Speaker 2"], {
      "Speaker 1": [[5, 10]],
    });
    render(
      <SplitSpeakersPanel
        {...baseProps({
          onRun,
          previews: { t1: { result: PREVIEW, signature } },
        })}
      />,
    );
    await userEvent.type(screen.getByLabelText("Number of people"), "2");
    await userEvent.type(
      screen.getByLabelText("Sample from (Speaker 1)"),
      "0:05",
    );
    await userEvent.type(
      screen.getByLabelText("Sample to (Speaker 1)"),
      "0:10",
    );
    await userEvent.type(screen.getByLabelText("Voice 1 name"), "Maya");
    expect(screen.getByRole("button", { name: "Hear Maya" })).toBeVisible();
    const turns = screen.getByRole("list", { name: "Speaker turns" });
    expect(within(turns).getByText("Maya + Speaker 2")).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Apply split" }));
    expect(onRun).toHaveBeenLastCalledWith({
      trackId: "t1",
      speakerCount: 2,
      names: ["Maya", "Speaker 2"],
      enrollment: { Maya: [[5, 10]] },
      mode: "apply",
    });

    // Another sample is another preview.
    const until = screen.getByLabelText("Sample to (Maya)");
    await userEvent.clear(until);
    await userEvent.type(until, "0:12");
    expect(screen.getByRole("button", { name: "Apply split" })).toBeGated();
  });

  it("blocks Apply split with a clear reason when an optional sample becomes incomplete after preview", async () => {
    const onRun = vi.fn();
    const sig = splitDraftSignature("t1", 2, null, null);
    render(
      <SplitSpeakersPanel
        {...baseProps({
          onRun,
          previews: { t1: { result: PREVIEW, signature: sig } },
        })}
      />,
    );
    await userEvent.type(screen.getByLabelText("Number of people"), "2");
    expect(
      screen.getByRole("button", { name: "Apply split" }),
    ).not.toHaveAttribute("aria-disabled", "true");

    await userEvent.type(
      screen.getByLabelText("Sample from (Speaker 1)"),
      "0:05",
    );
    expect(
      screen.getByText("Enter both From and To times, or clear both."),
    ).toBeVisible();
    const applyBtn = screen.getByRole("button", { name: "Apply split" });
    expect(applyBtn).toBeGated();
    expect(applyBtn).toHaveAccessibleDescription(
      "Fix the highlighted voice sample or name fields first.",
    );
    await userEvent.click(applyBtn);
    expect(onRun).not.toHaveBeenCalled();

    await userEvent.clear(screen.getByLabelText("Sample from (Speaker 1)"));
    expect(screen.getByRole("button", { name: "Apply split" })).toBeEnabled();
  });
});

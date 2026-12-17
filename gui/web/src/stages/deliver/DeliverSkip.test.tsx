import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  NEVER,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import { seedDeliverView, TRANSCRIPT_OPEN } from "./deliverWideFixture";
import { FIRST_RUN } from "./feedFixture";
import { listenOf } from "./listenFixture";
import { transcriptOptions } from "./transcriptFixtures";

function stageProps(
  overrides: Partial<DeliverStageProps> = {},
): DeliverStageProps {
  return {
    facts: {
      ...CLEAR_FACTS,
      suggestions: { total: 14, decided: 12 },
    },
    total: TOTAL,
    initialSettings: SETTINGS,
    initialChapters: CHAPTERS,
    initialClips: CLIPS,
    saveTo: "Field Notes/export",
    exportState: NEVER,
    getPlayheadSec: () => 0,
    listen: listenOf({ url: null }),
    transcript: transcriptOptions(),
    onFix: vi.fn(),
    onExport: vi.fn(),
    onChangeFolder: vi.fn(),
    onPlayFrom: vi.fn(),
    onPlayClip: vi.fn(),
    onFindClips: vi.fn(),
    onOpenClipInEdit: vi.fn(),
    ...overrides,
  };
}

describe("Deliver Slice 7B: In this export, Skip/Include, and Then links", () => {
  beforeEach(() => {
    localStorage.clear();
    seedDeliverView("episode", { ...TRANSCRIPT_OPEN, readinessOpen: false });
  });

  it("renders the In this export manifest for whole episode and omits empty/skipped lines cleanly", async () => {
    const first = render(<DeliverStage {...stageProps()} />);
    const manifest = screen.getByRole("region", { name: "In this export" });
    const inManifest = within(manifest);
    expect(inManifest.getByText("Episode audio")).toBeInTheDocument();
    expect(
      inManifest.getByText("4 chapters · in a chapters file"),
    ).toBeInTheDocument();
    expect(inManifest.getByText("Captions and transcript")).toBeInTheDocument();
    expect(inManifest.getByText("1 clip")).toBeInTheDocument();
    expect(
      inManifest.getByText("Left out: 2 pending cuts"),
    ).toBeInTheDocument();
    expect(
      inManifest.getByText("Left out: 2 clip ideas to decide"),
    ).toBeInTheDocument();
    await expectNoA11yViolations(first.container);
    first.unmount();

    // Part mode with empty chapters & skipped empty clips: keeps Captions and transcript,
    // Chapters link gets unique aria-label, skipped clips omitted
    const partRender = render(
      <DeliverStage
        {...stageProps({
          initialSettings: {
            ...SETTINGS,
            part: { mode: "part", start: 30, end: 90, name: "Highlight" },
          },
          initialChapters: [],
          initialClips: [],
          deliverSkip: ["clips"],
          exportOptions: {
            formats: [{ id: "mp3", label: "MP3", bytesPerSecond: 16000 }],
            wavAlwaysWritten: true,
            range: true,
            loudness: {
              choice: "podcast",
              onChoice: vi.fn(),
            },
          },
        })}
      />,
    );
    const updated = within(
      screen.getByRole("region", { name: "In this export" }),
    );
    expect(updated.getByText("Part 0:30.0–1:30.0")).toBeInTheDocument();
    expect(updated.getByText("Captions and transcript")).toBeInTheDocument();
    expect(updated.getByText(/No chapters yet/)).toBeInTheDocument();
    expect(
      updated.getByRole("button", { name: "Go to Chapters" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Go to Chapters after export" }),
    ).toBeInTheDocument();
    expect(updated.queryByText(/clip/)).toBeNull();
    partRender.unmount();

    // Whole-episode named loudness export displays Audio only in the manifest
    render(
      <DeliverStage
        {...stageProps({
          initialSettings: SETTINGS,
          exportOptions: {
            formats: [{ id: "mp3", label: "MP3", bytesPerSecond: 16000 }],
            wavAlwaysWritten: true,
            range: true,
            loudness: {
              choice: "podcast",
              onChoice: vi.fn(),
            },
          },
        })}
      />,
    );
    const namedManifest = within(
      screen.getByRole("region", { name: "In this export" }),
    );
    expect(namedManifest.getByText("Audio only")).toBeInTheDocument();
    expect(namedManifest.queryByText("Captions and transcript")).toBeNull();
  });

  it("toggles Skip for this episode and Include, managing focus, manifest, Next exclusion, and Undo skip toast", async () => {
    const user = userEvent.setup();
    seedDeliverView("chapters", { ...TRANSCRIPT_OPEN, readinessOpen: false });
    const { container } = render(
      <DeliverStage
        {...stageProps({
          initialChapters: [],
          listenFacts: { kind: "none" },
          showLink: true,
          showClips: false,
        })}
      />,
    );

    // Chapters holds nothing -> Skip for this episode is offered
    const skipBtn = screen.getByRole("button", {
      name: "Skip for this episode",
    });
    await user.click(skipBtn);

    // Focus moves to Include button, rail updates to Skipped for this episode, and Undo skip toast shows
    const includeBtn = await screen.findByRole("button", {
      name: "Include Chapters in this episode",
    });
    expect(includeBtn).toHaveFocus();
    expect(screen.getByText("Skipped for this episode")).toBeInTheDocument();
    expect(screen.getByText("Skipped Chapters")).toBeInTheDocument();
    const undoBtn = screen.getByRole("button", { name: "Undo skip" });
    await expectNoA11yViolations(container);

    // Switching back to Episode file shows skipped chapters and After export jumps past skipped Chapters to Listen link
    useDawStore.getState().setDeliverView({ open: "episode" });
    await waitFor(() => {
      expect(
        screen.getByText("Chapters · skipped for this episode"),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("button", { name: "Go to Listen link" }),
    ).toBeInTheDocument();

    // Clicking Undo skip reverts skip
    await user.click(undoBtn);
    await waitFor(() => {
      expect(screen.getByText("Included Chapters")).toBeInTheDocument();
    });
    expect(screen.getByText(/No chapters yet/)).toBeInTheDocument();

    // Return to Chapters, skip again, then click Include -> focus moves to Chapters bench heading
    useDawStore.getState().setDeliverView({ open: "chapters" });
    const skipAgain = await screen.findByRole("button", {
      name: "Skip for this episode",
    });
    await user.click(skipAgain);
    const includeAgain = await screen.findByRole("button", {
      name: "Include Chapters in this episode",
    });
    await user.click(includeAgain);
    const heading = screen.getByRole("heading", { name: "Chapters" });
    expect(heading).toHaveFocus();
  });

  it("enforces role skip gating and switches After export: to Then: when afterExportLine is false", async () => {
    const user = userEvent.setup();
    render(
      <DeliverStage
        {...stageProps({
          initialChapters: [],
          initialClips: [],
          listenFacts: { kind: "none" },
          skippableOutputs: ["chapters", "feed"],
          afterExportLine: false,
          deliverSkip: ["chapters"],
          feed: {
            data: {
              load: "ready",
              served: { view: FIRST_RUN, itemXml: "<item/>" },
              request: undefined,
              problem: null,
              act: vi.fn(),
              refresh: vi.fn(),
              dismissProblem: vi.fn(),
            },
            access: "editor",
            onOpenSource: vi.fn(),
          },
        })}
      />,
    );

    // Episode bench uses "Then:" instead of "After export:" and skips skipped Chapters -> Listen link
    expect(screen.queryByText(/After export:/)).toBeNull();
    expect(screen.getByText(/Then:/)).toBeInTheDocument();
    const goListen = screen.getByRole("button", { name: "Go to Listen link" });
    await user.click(goListen);

    // Listen link is NOT in skippableOutputs -> no Skip for this episode button
    expect(
      screen.queryByRole("button", { name: "Skip for this episode" }),
    ).toBeNull();

    // Navigate via "Go to Show notes and feed" -> Show notes and feed IS in skippableOutputs
    await user.click(
      screen.getByRole("button", { name: "Go to Show notes and feed" }),
    );
    expect(
      await screen.findByRole("button", { name: "Skip for this episode" }),
    ).toBeInTheDocument();
  });

  it("never shows Skip when an optional output already has content and hides Then at the last output", () => {
    seedDeliverView("clips", { ...TRANSCRIPT_OPEN, readinessOpen: false });
    render(<DeliverStage {...stageProps()} />);
    expect(
      screen.queryByRole("button", { name: "Skip for this episode" }),
    ).toBeNull();
    expect(screen.queryByText(/Then:/)).toBeNull();
  });
});

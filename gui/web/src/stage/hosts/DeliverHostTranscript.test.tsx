import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadHostCommandQueue: async () => [],
  loadHostAttention: async () => ({ pending: 0, conflicts: [] }),
}));

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  exportTranscript: vi.fn(),
  listExportedFiles: vi.fn(),
}));

import { startBounce } from "../../commands/bounceRunnerHandle";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import type { BounceRequest } from "../../edit/exportRange";
import { FeaturesContext } from "../../extensions/FeaturesContext";
import {
  seedDeliverView,
  TRANSCRIPT_OPEN,
} from "../../stages/deliver/deliverWideFixture";
import { useDawStore } from "../../state/dawStore";
import { first } from "../../test/at";
import {
  BOUNCE_FINISHED,
  EXPORT_FINISHED,
  fakeExportServer,
} from "../../test/fakeExportServer";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { BounceRunnerProvider } from "./bounceRunner";
import { DeliverStage } from "./DeliverStage";
import { ExportFlowProvider } from "./exportFlow";
import { ShareFlowProvider } from "./shareFlow";

const PATH = "/tmp/ep/episode.sharecut";

const FULL_MIX: BounceRequest = {
  range: null,
  trackIds: null,
  source: "mix",
  formats: ["wav"],
};

const dryRun = {
  language: "en",
  turns: 1,
  duration_sec: 3,
  preview: [{ speaker: "Maya", start_sec: 0, text: "Hello there." }],
  cue_sample: null,
  files: [],
  text: null,
};

function Host() {
  return (
    <FeaturesContext.Provider
      value={{ ready: true, manifest: { api_version: 1, features: [] } }}
    >
      <ExportFlowProvider>
        <BounceRunnerProvider>
          <ShareFlowProvider>
            <DeliverStage />
          </ShareFlowProvider>
        </BounceRunnerProvider>
      </ExportFlowProvider>
    </FeaturesContext.Provider>
  );
}

function asHost(withTranscript: boolean) {
  const project = minimalProject({ tracks: [sampleTrack()] });
  useDawStore.getState().hydrate(PATH, {
    ...project,
    transcript: withTranscript
      ? ({ language: "en", words: [] } as unknown as typeof project.transcript)
      : null,
  });
  useDawStore.setState({
    stage: "deliver",
    guestMode: null,
    activityJob: null,
  });
}

let server: ReturnType<typeof fakeExportServer>;

const RUNNING = "An export is running. It writes the transcript too.";

beforeEach(() => {
  server = fakeExportServer();
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  vi.mocked(api.exportTranscript).mockReset().mockResolvedValue(dryRun);
  vi.mocked(api.listExportedFiles).mockReset().mockResolvedValue({
    files: [],
    archive: null,
    folder: null,
    lastExportedAt: null,
  });
  seedDeliverView();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("Transcript on the Deliver stage", () => {
  it("previews the edited transcript and the palette command focuses Export", async () => {
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    expect(await screen.findByText("Hello there.")).toBeVisible();
    act(() => {
      void execute("export.transcript", {}, { skipWhen: true });
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Export 2 files" }),
      ).toHaveFocus(),
    );
    expect(useDawStore.getState().pendingDeliverItem).toBeNull();
  });

  it("opens Episode file and its Transcript row for the palette command from another output", async () => {
    asHost(true);
    seedDeliverView("chapters");
    render(<Host />);
    await screen.findByRole("button", { name: /Add at playhead/ });
    act(() => {
      void execute("export.transcript", {}, { skipWhen: true });
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Export 2 files" }),
      ).toHaveFocus(),
    );
    expect(useDawStore.getState().deliverView).toMatchObject({
      open: "episode",
      expanded: { transcript: true },
    });
  });

  it("sends a project without a transcript to Prepare", async () => {
    asHost(false);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    expect(await screen.findByText("Transcribe first")).toBeVisible();
    expect(api.exportTranscript).not.toHaveBeenCalled();
  });

  it("clears a pending transcript deep-link item on project switch", async () => {
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    await screen.findByText("Hello there.");
    act(() => {
      void execute("export.transcript", {}, { skipWhen: true });
    });
    useDawStore.getState().hydrate("/tmp/other.sharecut", minimalProject());
    expect(useDawStore.getState().pendingDeliverItem).toBeNull();
  });

  it("keeps the Episode file presence note stable while the real host preview loads", async () => {
    let releasePreview!: (value: typeof dryRun) => void;
    const preview = new Promise<typeof dryRun>((resolve) => {
      releasePreview = resolve;
    });
    vi.mocked(api.exportTranscript).mockReturnValueOnce(preview);
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    const note = await screen.findByText(
      "Available captions and transcript are included with every audio export. Choose more files in Transcript below.",
    );
    expect(note).toBeVisible();
    const originalNote = note.textContent!;
    await waitFor(() => expect(api.exportTranscript).toHaveBeenCalledTimes(1));
    expect(screen.queryByText("Hello there.")).toBeNull();
    await act(async () => releasePreview(dryRun));
    expect(await screen.findByText("Hello there.")).toBeVisible();
    expect(note.textContent).toBe(originalNote);
    expect(screen.getByText(originalNote)).toBe(note);
    expect(api.exportTranscript).toHaveBeenCalledTimes(1);
  });

  it("keeps the qualified note and Prepare action when nothing is transcribed", async () => {
    asHost(false);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    await screen.findByText("Transcribe first");
    expect(
      screen.getByText(
        "Available captions and transcript are included with every audio export. Choose more files in Transcript below.",
      ),
    ).toBeVisible();
    const transcript = screen.getByRole("region", { name: "Transcript" });
    expect(
      within(transcript).queryByRole("button", { name: /^Export/ }),
    ).toBeNull();
    expect(api.exportTranscript).not.toHaveBeenCalled();
    expect(server.exportRequests).toHaveLength(0);
    await userEvent.click(
      within(transcript).getByRole("button", { name: "Go to Prepare" }),
    );
    await waitFor(() => expect(useDawStore.getState().stage).toBe("prepare"));
    expect(api.exportTranscript).not.toHaveBeenCalled();
  });

  it("lists the exported transcript files again when an audio export finishes", async () => {
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    await screen.findByText("Hello there.");
    await waitFor(() => expect(api.listExportedFiles).toHaveBeenCalledTimes(1));
    await userEvent.click(
      first(screen.getAllByRole("button", { name: "Export" })),
    );
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    await act(async () => server.settle(EXPORT_FINISHED));
    await waitFor(() => expect(api.listExportedFiles).toHaveBeenCalledTimes(2));
  });

  it("blocks Transcript Export while an audio export runs", async () => {
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    await screen.findByText("Hello there.");
    await userEvent.click(
      first(screen.getAllByRole("button", { name: "Export" })),
    );
    await waitFor(() => expect(server.exportRequests).toHaveLength(1));
    expect((await screen.findAllByText(RUNNING)).length).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: "Export 2 files" }),
    ).toBeDisabled();
  });

  it("blocks Transcript Export while a bounce runs and leaves its files alone when it finishes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    asHost(true);
    seedDeliverView("episode", TRANSCRIPT_OPEN);
    render(<Host />);
    await screen.findByText("Hello there.");
    await waitFor(() => expect(api.listExportedFiles).toHaveBeenCalledTimes(1));
    await act(async () => await startBounce(FULL_MIX));
    await waitFor(() => expect(server.bounceRequests).toHaveLength(1));
    expect((await screen.findAllByText(RUNNING)).length).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: "Export 2 files" }),
    ).toBeDisabled();
    await act(async () => server.settle(BOUNCE_FINISHED));
    await waitFor(() =>
      expect([...useDawStore.getState().jobFeedback.values()]).toContainEqual({
        kind: "ready",
        outcome: { kind: "verified", copy: "Exported the full mix as WAV" },
        surface: "toast",
      }),
    );
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(api.listExportedFiles).toHaveBeenCalledTimes(1);
  });
});

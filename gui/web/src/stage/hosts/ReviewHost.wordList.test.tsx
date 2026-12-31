import { act, render, renderHook, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { suggestGlossaryEntry } from "../../api";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { resetDocumentAuthority } from "../../document/authorityState";
import { ReviewStage } from "../../review/ReviewStage";
import { useDawStore } from "../../state/dawStore";
import { resetFeedbackRepeatForTests } from "../../state/uiSlice";
import { applyServerSnapshot } from "../../test/applyServerSnapshot";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { forgetWordListOffersForTests } from "../../transcript/wordListOffer";
import type { HistoryEntryId } from "../../types/project";
import { useReviewQueue } from "./useReviewQueue";

const wire = vi.hoisted(() => ({
  correct: vi.fn(),
  approve: vi.fn(),
  check: vi.fn(),
  mark: vi.fn(),
}));
vi.mock("../../services/offlineQueue/offlineAttention", () => ({
  useRoomToneWaitIds: () => new Set<string>(),
  useOfflineAttention: () => ({
    pending: 0,
    conflicts: [],
    recoverySelection: null,
    status: "ready",
    loaded: true,
    settling: false,
  }),
  dismissAllConflicts: vi.fn(),
  refreshOfflineAttention: vi.fn(),
}));
vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  loadTranscriptCheck: wire.check,
  markTranscriptCheckDone: wire.mark,
  correctTranscriptWord: wire.correct,
  approveEdits: wire.approve,
  suggestGlossaryEntry: vi.fn(),
  addGlossaryEntry: vi.fn(),
  removeGlossaryEntry: vi.fn(),
}));

const ENTRY = {
  id: "entry-1",
  match: "valid",
  replace: "Wazzu",
  match_type: "word" as const,
  scope: "episode" as const,
  added_at: "2026-01-01T00:00:00Z",
};
const YES = {
  suggest: true,
  reason: null,
  already: false,
  entry: ENTRY,
  occurrences: 1,
  scope: "episode" as const,
};

let path = "";
let runs = 0;
const toast = () => useDawStore.getState().feedbackToast;

function project() {
  const word = (text: string, index: number, unsure: boolean) => ({
    text,
    start: 1 + index,
    end: 1.4 + index,
    confidence: unsure ? 0.4 : 0.95,
    unsure,
    word_index: index,
    mappable: true,
    timeline_start: 1 + index,
    timeline_end: 1.4 + index,
  });
  return minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    pending_edits: [
      pendingEditView({
        id: "p1",
        label: "Proposal",
        track_id: "host",
        timeline_start: 1,
        timeline_end: 3.4,
        unsure_words: [{ i: 1, text: "valid" }].map(({ i, text }) => ({
          track_id: "host",
          source_id: null,
          word_index: i,
          text,
          confidence: 0.4,
        })),
      }),
    ],
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          text: "anchor valid tail",
          start: 1,
          end: 3.4,
          timeline_start: 1,
          timeline_end: 3.4,
          timeline_spans: [{ start: 1, end: 3.4 }],
          mappable: true,
          words: [
            word("anchor", 0, false),
            word("valid", 1, true),
            word("tail", 2, false),
          ],
        },
      ],
    },
  });
}

function App({ guestShare = false }: { guestShare?: boolean }) {
  const queue = useReviewQueue(guestShare);
  return <ReviewStage {...queue.stageProps} />;
}

async function fixValid(text: string) {
  await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  const box = screen.getByRole("textbox", {
    name: "Corrected text for “valid”",
  });
  await userEvent.clear(box);
  await userEvent.type(box, text);
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await act(async () => {});
}

beforeEach(() => {
  vi.clearAllMocks();
  forgetWordListOffersForTests();
  resetFeedbackRepeatForTests();
  clearRegisteredCommands();
  registerDawCommands();
  path = `/tmp/review-word-list-${++runs}/episode.sharecut`;
  stubViewportShell("desktop");
  useDawStore.getState().hydrate(path, project());
  useDawStore.setState({
    stage: "review",
    guestMode: null,
    shellBreakpoint: "desktop",
    feedbackToast: null,
  });
  resetDocumentAuthority(path);
  void act(() =>
    applyServerSnapshot({
      server_seq: 1,
      state_token: "test",
      project: project(),
    }),
  );
  wire.check.mockReset().mockResolvedValue(null);
  wire.mark.mockReset();
  wire.correct.mockReset().mockResolvedValue("h1" as HistoryEntryId);
  vi.mocked(suggestGlossaryEntry)
    .mockReset()
    .mockResolvedValue({ ...YES, suggest: false, reason: "common_word" });
});
afterEach(() => resetDocumentAuthority());

it("offers Add to word list on the toast of a fixed unsure word", async () => {
  vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  render(<App />);
  await fixValid("Wazzu");
  expect(suggestGlossaryEntry).toHaveBeenCalledWith(
    path,
    "valid",
    "Wazzu",
    expect.any(AbortSignal),
  );
  expect(toast()).toMatchObject({
    message: "Fixed “valid” to “Wazzu”",
    undo: "h1",
    action: { label: "Add to word list" },
  });
});

it("keeps the plain fix toast when the server declines", async () => {
  render(<App />);
  await fixValid("Wazzu");
  expect(toast()).toMatchObject({
    message: "Fixed “valid” to “Wazzu”",
    action: null,
  });
});

it("never asks when the word is not changed", async () => {
  render(<App />);
  await userEvent.click(screen.getByRole("button", { name: /Proposal/ }));
  await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
  await userEvent.click(screen.getByRole("button", { name: "Save" }));
  await act(async () => {});
  expect(suggestGlossaryEntry).not.toHaveBeenCalled();
});

it("stops the request when the correction fails", async () => {
  let signal: AbortSignal | undefined;
  vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
    signal = args[3];
    return new Promise(() => {});
  });
  wire.correct.mockRejectedValue(new Error("Refused."));
  render(<App />);
  await fixValid("Wazzu");
  expect(signal?.aborted).toBe(true);
  expect(toast()?.action ?? null).toBeNull();
});

const DONE_CHECK = {
  status: "done",
  clear: true,
  stale: false,
  mode: "require",
  fingerprint: "f1",
  low_confidence_words: 0,
  low_confidence_threshold: 0.5,
};

async function decideWord(text: string) {
  const view = renderHook(() => useReviewQueue());
  await act(async () => {});
  await act(async () => {
    await view.result.current.stageProps.onDecide({
      ids: ["word:host::1", "edit:p1"],
      result: "applied",
      text,
    });
  });
}

it("keeps the plain toast when the fix leaves a cut held for a closer look", async () => {
  vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  await decideWord("Wazzu");
  expect(toast()?.message).toMatch(/held for a closer look|held 1/);
  expect(toast()?.action ?? null).toBeNull();
});

it("offers Add on the toast that carries the check note", async () => {
  vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  wire.check.mockResolvedValue(DONE_CHECK);
  wire.mark.mockRejectedValue(new Error("down"));
  render(<App />);
  await act(async () => {});
  await fixValid("Wazzu");
  expect(toast()).toMatchObject({
    message:
      "Fixed “valid” to “Wazzu”. The transcript check could not be kept. Mark it checked again.",
    action: { label: "Add to word list" },
  });
});

it("never asks for a guest session", async () => {
  vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
  useDawStore.setState({
    guestMode: "edit",
    shareCapabilities: ["play", "view", "comment", "edit"],
  });
  await decideWord("Wazzu");
  expect(suggestGlossaryEntry).not.toHaveBeenCalled();
  expect(toast()?.action ?? null).toBeNull();
});

it("posts no toast when the project switched during the wait", async () => {
  vi.mocked(suggestGlossaryEntry).mockReturnValue(new Promise(() => {}));
  render(<App />);
  await fixValid("Wazzu");
  expect(toast()).toBeNull();
  useDawStore.setState({
    projectEpoch: useDawStore.getState().projectEpoch + 1,
  });
  const signal = vi.mocked(suggestGlossaryEntry).mock.calls[0]![3]!;
  await vi.waitFor(() => expect(signal.aborted).toBe(true));
  await act(async () => {});
  expect(toast()).toBeNull();
});

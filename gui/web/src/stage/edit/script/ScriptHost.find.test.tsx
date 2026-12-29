import {
  act,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../../../api/documentEdits";
import {
  loadCommandQueue,
  loadHostCommandQueue,
} from "../../../services/offlineQueue/offlineStore";
import { useDawStore } from "../../../state/dawStore";
import {
  COMMENTER_CAPABILITIES,
  clipRow,
  EDITOR_CAPABILITIES,
  pendingEditView,
} from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { ApiError } from "../../../utils/apiError";
import { resetQueuedCutsForTests } from "./cutHits";
import { ScriptHost } from "./ScriptHost";
import { useScriptFind } from "./useScriptFind";
import { useScriptModel } from "./useScriptModel";

const preview = vi.hoisted(() => vi.fn());
const replace = vi.hoisted(() => vi.fn());
vi.mock("../../../api", async (original) => ({
  ...(await original<typeof import("../../../api")>()),
  previewTranscriptReplacement: preview,
  replaceTranscriptMatches: replace,
}));
vi.mock("../../../api/documentEdits", async (original) => ({
  ...(await original<typeof import("../../../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));
const queueRows = vi.hoisted(() => ({
  host: [] as { command_id: string }[],
  share: [] as { command_id: string }[],
}));
vi.mock("../../../services/offlineQueue/offlineStore", async (original) => ({
  ...(await original<
    typeof import("../../../services/offlineQueue/offlineStore")
  >()),
  loadHostCommandQueue: vi.fn(async () => queueRows.host),
  loadCommandQueue: vi.fn(async () => queueRows.share),
}));
vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));
const scrolled = vi.hoisted(() => ({ to: [] as number[] }));
vi.mock("../../../system/ScriptPane", async (original) => {
  const actual = await original<typeof import("../../../system/ScriptPane")>();
  const { forwardRef, useImperativeHandle, useRef } = await import("react");
  return {
    ...actual,
    ScriptPane: forwardRef<
      import("../../../system/ScriptPane").ScriptPaneHandle,
      import("../../../system/ScriptPane").ScriptPaneProps
    >((props, ref) => {
      const inner =
        useRef<import("../../../system/ScriptPane").ScriptPaneHandle>(null);
      useImperativeHandle(
        ref,
        () => ({
          clearScrollIntent: () => inner.current?.clearScrollIntent(),
          focusFind: () => inner.current?.focusFind() ?? false,
          focusWord: (index) => inner.current?.focusWord(index) ?? false,
          wordStop: (index) => inner.current?.wordStop(index) ?? null,
          scrollToWord: (index, block) => {
            scrolled.to.push(index);
            return inner.current?.scrollToWord(index, block) ?? false;
          },
          revealWords: (first, last) =>
            inner.current?.revealWords(first, last) ?? false,
        }),
        [],
      );
      return <actual.ScriptPane {...props} ref={inner} />;
    }),
  };
});

const CLIPS = {
  clip_count: 2,
  tracks: {
    host: [
      clipRow({
        id: "host-clip",
        track_id: "host",
        source_end: 60,
        timeline_end: 60,
      }),
    ],
    guest: [
      clipRow({
        id: "guest-clip",
        track_id: "guest",
        source_end: 60,
        timeline_end: 60,
      }),
    ],
  },
};

const bar = () => screen.getByRole("search", { name: "Find in transcript" });
const findField = () => screen.getByRole("searchbox", { name: "Find" });

async function openFind() {
  render(<ScriptHost />);
  await userEvent.click(
    screen.getByRole("button", { name: "Find in transcript" }),
  );
}

function updateWords(words: ReturnType<typeof scriptWord>[], loading = false) {
  act(() =>
    useDawStore.setState(({ project }) => ({
      project: project && {
        ...project,
        meta: { ...project.meta, hydration: { transcript_words: !loading } },
        transcript: { utterances: [scriptUtterance("host", "Maya", words)] },
      },
    })),
  );
}

beforeEach(() => {
  resetQueuedCutsForTests();
  preview.mockReset();
  replace.mockReset();
  preview.mockResolvedValue({
    matches: [],
    count: 2,
    skipped_words: 0,
    preview_token: "tok-1",
  });
  replace.mockResolvedValue({ queued: false });
  queueRows.host = [];
  queueRows.share = [];
  vi.mocked(loadHostCommandQueue).mockClear();
  vi.mocked(loadCommandQueue).mockClear();
  vi.mocked(submitDocumentCommand).mockReset();
  vi.mocked(submitDocumentCommand).mockResolvedValue({
    type: "Applied",
    history_head_id: "head-1",
  });
  useDawStore.setState({
    statusAnnouncement: "",
    feedbackToast: null,
    rangeBusy: false,
    joinMutationInFlight: false,
  });
  seedScript();
});

describe("ScriptHost Find", () => {
  it("counts matches and says the count in the pane's live region", async () => {
    await openFind();
    await userEvent.type(findField(), "maya");
    expect(bar()).toHaveTextContent("1 of 1");
    expect(
      screen.getAllByRole("status").map((region) => region.textContent),
    ).toContain("1 of 1");
    await userEvent.clear(findField());
    await userEvent.type(findField(), "zzz");
    expect(bar()).toHaveTextContent("No matches");
  });

  it("marks the current match and steps through the hits with Enter", async () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("go", 0, 1),
          scriptWord("on", 1, 2),
          scriptWord("go", 2, 3),
        ]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "go");
    expect(bar()).toHaveTextContent("1 of 2");
    expect(
      screen.getAllByRole("button", { name: /^go/ })[0],
    ).toHaveAccessibleName("go (current match)");
    await userEvent.keyboard("{Enter}");
    expect(bar()).toHaveTextContent("2 of 2");
    expect(
      screen.getAllByRole("button", { name: /^go/ })[1],
    ).toHaveAccessibleName("go (current match)");
    await userEvent.keyboard("{Enter}");
    expect(bar()).toHaveTextContent("1 of 2");
    await userEvent.click(
      screen.getByRole("button", { name: "Previous match" }),
    );
    expect(bar()).toHaveTextContent("2 of 2");
  });

  it("keeps the same current hit when an earlier hit is cut", async () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("go", 0, 1),
          scriptWord("go", 1, 2),
          scriptWord("go", 2, 3),
        ]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "go");
    await userEvent.keyboard("{Enter}");
    expect(bar()).toHaveTextContent("2 of 3");

    updateWords([], true);
    updateWords([
      scriptWord("go", 0, 2, { timeline_start: 1, timeline_end: 1.4 }),
      scriptWord("go", 1, 3, { timeline_start: 2, timeline_end: 2.4 }),
    ]);

    expect(bar()).toHaveTextContent("1 of 2");
    expect(
      screen.getAllByRole("button", { name: /^go/ })[0],
    ).toHaveAccessibleName("go (current match)");
  });

  it("says the same count again when Enter steps onto the only hit", async () => {
    await openFind();
    await userEvent.type(findField(), "maya");
    const spoken = () =>
      screen
        .getAllByRole("status")
        .map((region) => region.textContent)
        .find((text) => text?.includes("1 of 1"));
    const before = spoken();
    await userEvent.keyboard("{Enter}");
    expect(spoken()).not.toBe(before);
    expect(spoken()?.trim()).toBe("1 of 1");
  });

  it("closes on Escape and gives focus back to the Find button", async () => {
    await openFind();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("search")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Find in transcript" }),
    ).toHaveFocus();
  });

  it("selects every hit as one range over their time", async () => {
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: /Select all 1/ }));
    expect(useDawStore.getState().selection?.kind).toBe("range");
  });

  it("finds a phrase another speaker interrupts and selects only its own words", async () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [scriptWord("one", 0, 10)]),
        scriptUtterance("guest", "Anneke", [scriptWord("yes", 0, 12)]),
        scriptUtterance("host", "Maya", [scriptWord("thanks", 1, 14)]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "one thanks");
    expect(bar()).toHaveTextContent("1 of 1");
    expect(
      screen.getAllByRole("status").map((region) => region.textContent),
    ).toContain("1 of 1");
    await userEvent.click(screen.getByRole("button", { name: /Select all 1/ }));
    const selection = useDawStore.getState().selection;
    expect(selection?.kind).toBe("range");
    if (selection?.kind !== "range") return;
    expect(selection.target.track_ids).toEqual(["host"]);
    expect(selection.target.intervals).toEqual([
      { start: 10, end: 10.4 },
      { start: 14, end: 14.4 },
    ]);
  });

  it("scrolls to the first word of each interrupted hit as Next and Previous step", async () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [scriptWord("one", 0, 10)]),
        scriptUtterance("guest", "Anneke", [scriptWord("yes", 0, 12)]),
        scriptUtterance("host", "Maya", [scriptWord("thanks", 1, 14)]),
        scriptUtterance("host", "Maya", [scriptWord("one", 2, 20)]),
        scriptUtterance("guest", "Anneke", [scriptWord("yes", 1, 22)]),
        scriptUtterance("host", "Maya", [scriptWord("thanks", 3, 24)]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "one thanks");
    expect(bar()).toHaveTextContent("1 of 2");
    expect(scrolled.to.at(-1)).toBe(0);
    await userEvent.click(screen.getByRole("button", { name: "Next match" }));
    expect(bar()).toHaveTextContent("2 of 2");
    expect(scrolled.to.at(-1)).toBe(3);
    await userEvent.click(screen.getByRole("button", { name: "Next match" }));
    expect(bar()).toHaveTextContent("1 of 2");
    expect(scrolled.to.at(-1)).toBe(0);
    await userEvent.click(
      screen.getByRole("button", { name: "Previous match" }),
    );
    expect(bar()).toHaveTextContent("2 of 2");
    expect(scrolled.to.at(-1)).toBe(3);
  });

  it("replaces all through the preview token and toasts without a count", async () => {
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "Maia",
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace all" }));
    await waitFor(() => expect(replace).toHaveBeenCalled());
    expect(preview).toHaveBeenCalledWith("/tmp/ep", {
      search: "maya",
      replacement: "Maia",
      match_case: false,
    });
    expect(replace).toHaveBeenCalledWith(
      "/tmp/ep",
      { search: "maya", replacement: "Maia", match_case: false },
      "tok-1",
    );
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Replaced the matching words",
      ),
    );
    expect(useDawStore.getState().statusAnnouncement).not.toMatch(/\d/);
  });

  it("says a queued replace is still sending, with no count", async () => {
    replace.mockResolvedValue({ queued: true });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "Maia",
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace all" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Replace queued. Still sending.",
      ),
    );
  });

  it("shows the backend's refusal in the bar", async () => {
    preview.mockResolvedValue({
      matches: [],
      count: 0,
      skipped_words: 3,
      preview_token: "t",
    });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "Maia",
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace all" }));
    expect(await screen.findByText("No words to replace.")).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });

  it("offers Replace beside Replace all", async () => {
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "Maia",
    );
    expect(screen.getByRole("button", { name: "Replace" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Replace all" })).toBeVisible();
  });

  it("refuses Replace when a fresh preview puts another occurrence at the old index", async () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("go", 0, 1),
          scriptWord("go", 1, 2),
        ]),
      ],
    });
    preview.mockResolvedValue({
      matches: [
        {
          track_id: "host",
          source_id: null,
          start_word_index: 0,
          end_word_index: 0,
          before: "go",
          after: "stay",
          start: 2,
          end: 2.4,
          retimes_words: false,
        },
      ],
      count: 1,
      skipped_words: 0,
      preview_token: "after-cut",
    });
    await openFind();
    await userEvent.type(findField(), "go");
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "stay",
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace" }));
    expect(
      await screen.findByText("That match changed. Find it again."),
    ).toBeVisible();
    expect(replace).not.toHaveBeenCalled();
  });

  it.each(["播 客", "播客"])(
    "replaces a Chinese phrase when the server names it %s",
    async (before) => {
      seedScript({
        utterances: [
          scriptUtterance("host", "Maya", [
            scriptWord("播", 0, 1),
            scriptWord("客", 1, 2),
          ]),
        ],
      });
      preview.mockResolvedValue({
        matches: [
          {
            track_id: "host",
            source_id: null,
            start_word_index: 0,
            end_word_index: 1,
            before,
            after: "博客",
            start: 1,
            end: 2.4,
            retimes_words: true,
          },
        ],
        count: 1,
        skipped_words: 0,
        preview_token: "tok-zh",
      });
      await openFind();
      await userEvent.type(findField(), "播客");
      expect(bar()).toHaveTextContent("1 of 1");
      await userEvent.click(
        screen.getByRole("button", { name: "Show replace" }),
      );
      await userEvent.type(
        screen.getByRole("textbox", { name: "Replace with" }),
        "博客",
      );
      await userEvent.click(screen.getByRole("button", { name: "Replace" }));
      await waitFor(() => expect(replace).toHaveBeenCalledTimes(1));
      expect(replace.mock.calls[0]).toContain("tok-zh");
    },
  );

  const twoSpeakersSayUm = () =>
    seedScript({
      project: { clips: CLIPS },
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("um", 0, 10),
          scriptWord("so", 1, 12),
          scriptWord("um", 2, 20),
        ]),
        scriptUtterance("guest", "Anneke", [
          scriptWord("um", 0, 10.2),
          scriptWord("yes", 1, 25),
          scriptWord("um", 2, 30),
        ]),
      ],
    });

  it("cuts every hit as one command that keeps each speaker's audio apart", async () => {
    twoSpeakersSayUm();
    await openFind();
    await userEvent.type(findField(), "um");
    expect(bar()).toHaveTextContent("1 of 4");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 4" }));
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    const [path, type, payload] = vi.mocked(submitDocumentCommand).mock
      .calls[0] as [
      string,
      string,
      { action: string; mode: string; targets: unknown[] },
    ];
    expect([path, type, payload.action, payload.mode]).toEqual([
      "/tmp/ep",
      "EditSelectedRange",
      "cut",
      "ripple",
    ]);
    expect(
      payload.targets.map((target) => {
        const t = target as {
          track_ids: string[];
          intervals: { start: number; end: number }[];
        };
        return [t.track_ids, t.intervals];
      }),
    ).toEqual([
      [
        ["host"],
        [
          { start: 10, end: 10.4 },
          { start: 20, end: 20.4 },
        ],
      ],
      [
        ["guest"],
        [
          { start: 10.2, end: 10.6 },
          { start: 30, end: 30.4 },
        ],
      ],
    ]);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe("Cut 4 matches"),
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Cut 4 matches",
      undo: "head-1",
    });
  });

  it("says a queued cut is still sending", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
  });

  it("shows the refusal in the bar and cuts nothing", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new Error("Selected audio changed."),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText("Selected audio changed."),
    ).toBeInTheDocument();
    expect(useDawStore.getState().statusAnnouncement).not.toMatch(/^Cut/);
  });

  it("names held matches and says nothing was cut when the server holds a hit", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new ApiError(
        "A selected cut was not applied because the held edges need audio review. Repeat the call with the audio-check override (CLI --override-audio-checks).",
        "cut_scope_changed",
        409,
      ),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText(
        "Some of these matches are held for an audio check. Nothing was cut.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/override/)).toBeNull();
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  it("does not claim an audio check for another reason the server holds a cut", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new ApiError(
        "A selected cut was not applied because the selected audio no longer has one complete, continuous placement.",
        "cut_scope_changed",
        409,
      ),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText("Nothing was cut. The edit was not applied."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/audio check/)).toBeNull();
  });

  it("says what to do when targets overlap on one track", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new ApiError(
        "Two targets cover the same audio.",
        "overlapping_targets",
        409,
      ),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText(
        "Some matches overlap on one track, so nothing was cut. Try a narrower search or cut them in the timeline.",
      ),
    ).toBeInTheDocument();
  });

  it("does not say nothing was cut when the server turned the cut into a proposal", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      type: "Applied",
      command: { payload: { result: { proposed: true } } },
    });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all was suggested for review. Nothing was cut yet.",
      ),
    );
  });

  it("does not say Cut when the server did not apply the edit", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({ type: "Rejected" });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Nothing was cut. The edit was not applied.",
      ),
    );
    expect(useDawStore.getState().feedbackToast?.undo ?? null).toBeNull();
  });

  it("tells an offline editing guest the cut is queued as a suggestion", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: EDITOR_CAPABILITIES,
      project: { clips: CLIPS },
    });
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued as a suggestion for host review. Reconnect to send it.",
      ),
    );
    vi.restoreAllMocks();
  });

  it("refuses the same queued cut again after the project object is replaced, but not a different search", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
    act(() => {
      useDawStore.setState({ project: { ...useDawStore.getState().project! } });
    });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText(
        "Cut all is already queued. Wait for it to send.",
      ),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    await userEvent.clear(findField());
    await userEvent.type(findField(), "so");
    await userEvent.click(screen.getByRole("button", { name: /^Cut all/ }));
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
  });

  it("queues a Cut all once and refuses a second click until the project changes", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await userEvent.type(findField(), "maya");
    const button = screen.getByRole("button", { name: "Cut all 1" });
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
    await userEvent.click(button);
    expect(
      await screen.findByText(
        "Cut all is already queued. Wait for it to send.",
      ),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  async function cutAllFor(query: string) {
    await userEvent.clear(findField());
    await userEvent.type(findField(), query);
    await userEvent.click(screen.getByRole("button", { name: /^Cut all/ }));
  }

  it("refuses a cut queued earlier even after another cut was queued since", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand)
      .mockResolvedValueOnce({ queued: true, command_id: "c1" })
      .mockResolvedValueOnce({ queued: true, command_id: "c2" });
    queueRows.host = [{ command_id: "c1" }, { command_id: "c2" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await cutAllFor("so");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    await cutAllFor("maya");
    expect(
      await screen.findByText(
        "Cut all is already queued. Wait for it to send.",
      ),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledTimes(2);
  });

  it("cuts again once only its own row has left the queue", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand)
      .mockResolvedValueOnce({ queued: true, command_id: "c1" })
      .mockResolvedValueOnce({ queued: true, command_id: "c2" });
    queueRows.host = [{ command_id: "c1" }, { command_id: "c2" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await cutAllFor("so");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    queueRows.host = [{ command_id: "c2" }];
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(3));
  });

  it("is not blocked by an unrelated row in the queue", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "other" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
  });

  it("cuts the same search again in a new project even if its row is still queued", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    act(() => {
      useDawStore.setState({
        projectEpoch: useDawStore.getState().projectEpoch + 1,
      });
    });
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
  });

  it("reads the host queue for a host project and never the share queue", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    queueRows.share = [];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await cutAllFor("maya");
    expect(
      await screen.findByText(
        "Cut all is already queued. Wait for it to send.",
      ),
    ).toBeInTheDocument();
    expect(loadHostCommandQueue).toHaveBeenCalledWith(
      useDawStore.getState().projectPath,
    );
    expect(loadCommandQueue).not.toHaveBeenCalled();
  });

  it("reads the share queue by token for a share project and never the host queue", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: EDITOR_CAPABILITIES,
      project: { clips: CLIPS },
    });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [];
    queueRows.share = [{ command_id: "c1" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await cutAllFor("maya");
    expect(
      await screen.findByText(
        "Cut all is already queued. Wait for it to send.",
      ),
    ).toBeInTheDocument();
    expect(loadCommandQueue).toHaveBeenCalledWith("abc");
    expect(loadHostCommandQueue).not.toHaveBeenCalled();
  });

  it("submits nothing to a new project when the project switches during the queue read", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    let finish!: (rows: { command_id: string }[]) => void;
    vi.mocked(loadHostCommandQueue).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve as typeof finish;
        }) as ReturnType<typeof loadHostCommandQueue>,
    );
    await cutAllFor("maya");
    await waitFor(() => expect(useDawStore.getState().rangeBusy).toBe(true));
    act(() => {
      useDawStore.setState({
        projectPath: "/other/project",
        projectEpoch: useDawStore.getState().projectEpoch + 1,
        rangeBusy: false,
      });
    });
    await act(async () => {
      finish([]);
    });
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  it("says nothing was cut and releases rangeBusy when the queue cannot be read", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await cutAllFor("maya");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    vi.mocked(loadHostCommandQueue).mockRejectedValueOnce(
      new Error("IDB closed"),
    );
    await cutAllFor("maya");
    expect(
      await screen.findByText("Nothing was cut. Try again."),
    ).toBeInTheDocument();
    expect(screen.queryByText("IDB closed")).toBeNull();
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  it("says there are no audible words when no match can be placed", async () => {
    seedScript();
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: /^Cut all/ }));
    expect(
      await screen.findByText("No audible words in these matches."),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  it("tells an editing guest in the server's words why a match was held", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: EDITOR_CAPABILITIES,
      project: { clips: CLIPS },
    });
    vi.mocked(submitDocumentCommand).mockRejectedValue(
      new ApiError(
        "Reference's cut at 0:02.5 was not applied because the full recording is not available right now. Nothing was changed.",
        "cut_scope_changed",
        400,
      ),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    expect(
      await screen.findByText(
        "Reference's cut at 0:02.5 was not applied because the full recording is not available right now. Nothing was changed.",
      ),
    ).toBeInTheDocument();
  });

  it("cuts again when the queued Cut all was rejected on replay", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await userEvent.type(findField(), "maya");
    const button = screen.getByRole("button", { name: "Cut all 1" });
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
    queueRows.host = [];
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe("Cut 1 match"),
    );
    expect(submitDocumentCommand).toHaveBeenCalledTimes(2);
  });

  it("cuts again when the queued Cut all applied and was then undone", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({
      queued: true,
      command_id: "c1",
    });
    queueRows.host = [{ command_id: "c1" }];
    await openFind();
    await userEvent.type(findField(), "maya");
    const button = screen.getByRole("button", { name: "Cut all 1" });
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
    queueRows.host = [];
    act(() => {
      useDawStore.setState({ project: { ...useDawStore.getState().project! } });
    });
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe("Cut 1 match"),
    );
    expect(submitDocumentCommand).toHaveBeenCalledTimes(2);
  });

  it("says a host that is offline queued its own cut, not a suggestion", async () => {
    seedScript({ project: { clips: CLIPS } });
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      queued: true,
      command_id: "c1",
    });
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Cut all queued. Still sending.",
      ),
    );
    vi.restoreAllMocks();
  });

  it("leaves a new project's busy flag alone when a cut finishes after a project switch", async () => {
    seedScript({ project: { clips: CLIPS } });
    let finish!: (value: Record<string, unknown>) => void;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    await openFind();
    await userEvent.type(findField(), "maya");
    await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
    await waitFor(() => expect(useDawStore.getState().rangeBusy).toBe(true));
    act(() => {
      useDawStore.setState({
        projectEpoch: useDawStore.getState().projectEpoch + 1,
        rangeBusy: true,
      });
    });
    await act(async () => {
      finish({ type: "Applied", history_head_id: "head-1" });
    });
    expect(useDawStore.getState().rangeBusy).toBe(true);
  });

  it.each([
    ["rangeBusy", { rangeBusy: true }],
    ["joinMutationInFlight", { joinMutationInFlight: true }],
  ])(
    "refuses Cut all while %s is set and leaves it alone",
    async (_name, busy) => {
      seedScript({ project: { clips: CLIPS } });
      await openFind();
      await userEvent.type(findField(), "maya");
      useDawStore.setState(busy);
      await userEvent.click(screen.getByRole("button", { name: "Cut all 1" }));
      expect(
        await screen.findByText("Wait for the current edit to finish."),
      ).toBeInTheDocument();
      expect(submitDocumentCommand).not.toHaveBeenCalled();
      expect(useDawStore.getState()).toMatchObject(busy);
    },
  );

  it("releases rangeBusy after a cut lands and after one fails", async () => {
    seedScript({ project: { clips: CLIPS } });
    await openFind();
    await userEvent.type(findField(), "maya");
    const button = screen.getByRole("button", { name: "Cut all 1" });
    await userEvent.click(button);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe("Cut 1 match"),
    );
    expect(useDawStore.getState().rangeBusy).toBe(false);
    vi.mocked(submitDocumentCommand).mockRejectedValue(new Error("Nope."));
    await userEvent.click(button);
    expect(await screen.findByText("Nope.")).toBeInTheDocument();
    expect(useDawStore.getState().rangeBusy).toBe(false);
  });

  it("offers no Cut all to a suggesting guest", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    await openFind();
    await userEvent.type(findField(), "maya");
    expect(screen.queryByRole("button", { name: /Cut all/ })).toBeNull();
  });

  it("offers Cut all to an editing guest", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: EDITOR_CAPABILITIES,
      project: { clips: CLIPS },
    });
    await openFind();
    await userEvent.type(findField(), "maya");
    expect(screen.getByRole("button", { name: "Cut all 1" })).toBeVisible();
  });

  it("matches, selects all and replaces all across an applied cut", async () => {
    const boundary = {
      id: "cut-uh",
      track_id: "host",
      left_clip_id: "left",
      right_clip_id: "right",
      timeline_join_sec: 1.4,
      has_cutaway: true,
      cutaway_source_start: 1.4,
      cutaway_source_end: 2.0,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 1.4,
          end: 1.8,
        },
      ],
    };
    seedScript({
      project: {
        clips: CLIPS,
        edit_boundaries: [boundary],
      },
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("one", 0, 1.0, { timeline_end: 1.4 }),
          scriptWord("uh", 1, 1.4, {
            mappable: false,
            timeline_start: null,
            timeline_end: null,
          }),
          scriptWord("two", 2, 2.0, {
            timeline_start: 1.4,
            timeline_end: 1.8,
          }),
        ]),
      ],
    });
    preview.mockResolvedValue({
      matches: [
        {
          track_id: "host",
          source_id: null,
          start_word_index: 0,
          end_word_index: 2,
          before: "one two",
          after: "one three",
          start: 1.0,
          end: 1.8,
          retimes_words: false,
        },
      ],
      count: 1,
      skipped_words: 0,
      preview_token: "tok-cut",
    });
    await openFind();
    await userEvent.type(findField(), "one two");
    expect(bar()).toHaveTextContent("1 of 1");
    await userEvent.click(screen.getByRole("button", { name: "Select all 1" }));
    const selection = useDawStore.getState().selection;
    expect(selection?.kind).toBe("range");
    if (selection?.kind === "range") {
      expect(selection.target.intervals).toEqual([{ start: 1.0, end: 1.8 }]);
    }
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "one three",
    );
    await userEvent.click(screen.getByRole("button", { name: "Replace all" }));
    await waitFor(() =>
      expect(replace).toHaveBeenCalledWith(
        "/tmp/ep",
        { search: "one two", replacement: "one three", match_case: false },
        "tok-cut",
      ),
    );
  });

  it("skips a muted word overlapped by a pending edit in Find and Select all", async () => {
    seedScript({
      project: {
        clips: CLIPS,
        pending_edits: [
          pendingEditView({
            id: "pend-1",
            track_id: "host",
            track_ids: ["host"],
            applied: false,
            source_start: 1.0,
            source_end: 2.0,
          }),
        ],
      },
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("so", 0, 0.5, { timeline_end: 0.9 }),
          scriptWord("um", 1, 1.0, {
            timeline_end: 1.4,
            ignored: true,
          }),
          scriptWord("now", 2, 2.5, { timeline_end: 2.9 }),
          scriptWord("um", 3, 3.0, { timeline_end: 3.4 }),
        ]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "um");
    expect(bar()).toHaveTextContent("1 of 1");
    await userEvent.click(screen.getByRole("button", { name: "Select all 1" }));
    const selection = useDawStore.getState().selection;
    expect(selection?.kind).toBe("range");
    if (selection?.kind === "range") {
      expect(selection.target.intervals).toEqual([{ start: 3.0, end: 3.4 }]);
    }
    await userEvent.clear(findField());
    await userEvent.type(findField(), "so now");
    expect(bar()).toHaveTextContent("No matches");
  });

  it("deduplicates an utterance-straddling word for Find and Select all", async () => {
    seedScript({
      project: { clips: CLIPS },
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("hello", 0, 1.0, { timeline_end: 1.4 }),
          scriptWord("there", 1, 1.4, { timeline_end: 1.8 }),
        ]),
        scriptUtterance("host", "Maya", [
          scriptWord("there", 1, 1.4, { timeline_end: 1.8 }),
          scriptWord("friend", 2, 1.8, { timeline_end: 2.2 }),
        ]),
      ],
    });
    await openFind();
    await userEvent.type(findField(), "there there");
    expect(bar()).toHaveTextContent("No matches");
    await userEvent.clear(findField());
    await userEvent.type(findField(), "there friend");
    expect(bar()).toHaveTextContent("1 of 1");
    await userEvent.click(screen.getByRole("button", { name: "Select all 1" }));
    const selection = useDawStore.getState().selection;
    expect(selection?.kind).toBe("range");
    if (selection?.kind === "range") {
      expect(selection.target.intervals).toEqual([{ start: 1.4, end: 2.2 }]);
    }
  });

  it("returns backend preview.count from replaceAll instead of frontend count", async () => {
    seedScript();
    preview.mockResolvedValue({
      matches: [],
      count: 7,
      skipped_words: 1,
      preview_token: "tok-preview-count",
    });
    const { result } = renderHook(() => {
      const { model } = useScriptModel();
      return useScriptFind(
        model,
        { current: null },
        () => true,
        () => {},
      );
    });
    act(() => {
      result.current.openBar();
      result.current.setQuery("maya");
      result.current.setReplaceText("Maia");
    });
    let replacedCount = 0;
    await act(async () => {
      replacedCount = await result.current.replaceAll();
    });
    expect(replacedCount).toBe(7);
  });
});

describe("ScriptHost Find after the current match is gone", () => {
  it("Next goes on from the match that was cut", async () => {
    const all = Array.from({ length: 9 }, (_, i) =>
      scriptWord("go", i, i + 1, {
        timeline_start: i + 1,
        timeline_end: i + 1.4,
      }),
    );
    seedScript({ utterances: [scriptUtterance("host", "Maya", all)] });
    await openFind();
    await userEvent.type(findField(), "go");
    for (let i = 0; i < 4; i++) await userEvent.keyboard("{Enter}");
    expect(bar()).toHaveTextContent("5 of 9");
    updateWords([], true);
    updateWords(
      [1, 2, 3, 4, 6, 7, 8, 9].map((start, i) =>
        scriptWord("go", i, start, {
          timeline_start: i + 1,
          timeline_end: i + 1.4,
        }),
      ),
    );
    expect(bar()).toHaveTextContent("8 matches");
    await userEvent.click(screen.getByRole("button", { name: "Next match" }));
    expect(bar()).toHaveTextContent("5 of 8");
  });

  it("Previous goes back from the match that was cut, and Next wraps after the last", async () => {
    const all = (starts: number[]) =>
      starts.map((start) => scriptWord("go", start, start));
    seedScript({
      utterances: [scriptUtterance("host", "Maya", all([1, 2, 3]))],
    });
    await openFind();
    await userEvent.type(findField(), "go");
    await userEvent.keyboard("{Enter}{Enter}");
    expect(bar()).toHaveTextContent("3 of 3");
    updateWords(all([1, 2]));
    await userEvent.click(
      screen.getByRole("button", { name: "Previous match" }),
    );
    expect(bar()).toHaveTextContent("2 of 2");
    updateWords(all([1]));
    await userEvent.click(screen.getByRole("button", { name: "Next match" }));
    expect(bar()).toHaveTextContent("1 of 1");
  });

  it("Next goes on from the match that was muted", async () => {
    const w = (muted: boolean) =>
      Array.from({ length: 9 }, (_, i) =>
        scriptWord("go", i, i + 1, {
          timeline_start: i + 1,
          timeline_end: i + 1.4,
          ...(muted && i === 4 ? { ignored: true } : {}),
        }),
      );
    seedScript({ utterances: [scriptUtterance("host", "Maya", w(false))] });
    await openFind();
    await userEvent.type(findField(), "go");
    for (let i = 0; i < 4; i++) await userEvent.keyboard("{Enter}");
    updateWords(w(true));
    expect(bar()).toHaveTextContent("8 matches");
    await userEvent.click(screen.getByRole("button", { name: "Next match" }));
    expect(bar()).toHaveTextContent("5 of 8");
  });
});

import { act, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadHistoryPreview, undoHistory } from "../../../api";
import { submitDocumentCommand } from "../../../api/documentEdits";
import { loadDocumentState } from "../../../api/project";
import { clearRegisteredCommands, execute } from "../../../commands/execute";
import { runRangeAction } from "../../../commands/rangeActions";
import { registerDawCommands } from "../../../commands/register";
import { resetDocumentAuthority } from "../../../document/authorityState";
import type { DocumentSnapshot } from "../../../document/projectPatch";
import { makeRangeTarget } from "../../../edit/rangeSelection";
import { submitHistoryRestore } from "../../../services/historyRestore";
import { useDawStore } from "../../../state/dawStore";
import { applyServerSnapshot } from "../../../test/applyServerSnapshot";
import { deferred } from "../../../test/deferred";
import { COMMENTER_CAPABILITIES, clipRow } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
  serveScript,
} from "../../../test/scriptHostKit";
import type { CombinedUtterance, HistoryEntryId } from "../../../types/project";
import { registerCutToast } from "./cutToast";
import { ScriptHost } from "./ScriptHost";

vi.mock("../../../api/documentEdits", async (orig) => ({
  ...(await orig<typeof import("../../../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));
vi.mock("../../../api/project", async (orig) => ({
  ...(await orig<typeof import("../../../api/project")>()),
  loadDocumentState: vi.fn(),
}));
vi.mock("../../../api", async (orig) => ({
  ...(await orig<typeof import("../../../api")>()),
  undoHistory: vi.fn(),
  loadHistoryPreview: vi.fn(),
}));
vi.mock("../../../services/historyRestore", () => ({
  submitHistoryRestore: vi.fn(),
}));

const state = () => useDawStore.getState();
const words = (numbering: number) => [
  scriptUtterance("host", "Maya", [
    scriptWord("one", numbering, 10),
    scriptWord("two", numbering + 1, 10.5),
    scriptWord("three", numbering + 2, 11),
    scriptWord("four", numbering + 3, 11.5),
  ]),
];

let get: ReturnType<typeof deferred<DocumentSnapshot>>;
let cuts = 0;

function replyNeedsFetch() {
  vi.mocked(submitDocumentCommand).mockImplementation(async () => {
    const seq = 1 + ++cuts;
    applyServerSnapshot({ server_seq: seq, resync: true });
    return {
      type: "Applied",
      history_head_id: `h${cuts}` as HistoryEntryId,
    };
  });
}

function pick(start: number, end = start) {
  act(() =>
    state().setSelection(
      {
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: start,
        endWordIndex: end,
      },
      null,
    ),
  );
}

async function cut(start: number, end = start) {
  pick(start, end);
  await act(async () => {
    await runRangeAction("cut");
  });
}

function allowUndo() {
  const project = state().project!;
  act(() =>
    useDawStore.setState({
      project: {
        ...project,
        history: {
          ...project.history!,
          can_undo: true,
          head_id: "h0" as HistoryEntryId,
        },
      },
    }),
  );
}

const struck = () =>
  Array.from(
    document.querySelectorAll(".sys-script-word[data-state='cut']"),
    (el) => el.textContent,
  );

function seed(
  utterances: CombinedUtterance[] = words(0),
  over: Parameters<typeof seedScript>[0] = {},
) {
  seedScript({
    utterances,
    project: {
      clips: {
        clip_count: 1,
        tracks: {
          host: [
            clipRow({
              id: "h",
              track_id: "host",
              source_end: 200,
              timeline_end: 200,
            }),
          ],
        },
      },
    },
    ...over,
  });
  serveScript();
  useDawStore.setState({
    stage: "edit",
    projectEpoch: 1,
    rangeBusy: false,
    shellBreakpoint: "desktop",
    feedbackToast: null,
    afterCut: null,
    landedCut: null,
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  cuts = 0;
  resetDocumentAuthority();
  clearRegisteredCommands();
  registerDawCommands();
  registerCutToast();
  get = deferred<DocumentSnapshot>();
  vi.mocked(loadDocumentState).mockImplementation(() => get.promise);
  replyNeedsFetch();
  seed();
});

describe("words cut before the new transcript lands", () => {
  it("strikes and names the picked words and no others", async () => {
    render(<ScriptHost />);
    await cut(1, 2);
    expect(struck()).toEqual(["two", "three"]);
    expect(screen.getByRole("button", { name: "two (cut)" })).toBeVisible();
    expect(screen.getByRole("button", { name: "one" })).toBeVisible();
  });

  it("keeps the first cut struck through a second one", async () => {
    render(<ScriptHost />);
    await cut(0);
    await cut(2);
    expect(struck()).toEqual(["one", "three"]);
  });

  it("strikes nothing before the reply", async () => {
    const reply = deferred<never>();
    vi.mocked(submitDocumentCommand).mockImplementation(() => reply.promise);
    render(<ScriptHost />);
    act(() =>
      state().setSelection(
        {
          kind: "transcriptRange",
          trackId: "host",
          sourceId: null,
          startWordIndex: 1,
          endWordIndex: 1,
        },
        null,
      ),
    );
    act(() => {
      void runRangeAction("cut");
    });
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalled());
    expect(struck()).toEqual([]);
  });

  it.each([
    ["refused", async () => Promise.reject(new Error("refused"))],
    ["queued", async () => ({ queued: true, command_id: "c1" })],
    ["not applied", async () => ({ type: "Rejected" })],
  ])("never strikes a cut that is %s", async (_how, reply) => {
    vi.mocked(submitDocumentCommand).mockImplementation(async () => {
      applyServerSnapshot({ server_seq: 2, resync: true });
      return (await reply()) as never;
    });
    render(<ScriptHost />);
    await cut(1);
    expect(struck()).toEqual([]);
  });

  it("never strikes a suggested cut", async () => {
    seed(words(0), {
      projectPath: "share:token",
      guestMode: "comment",
      shareCapabilities: [...COMMENTER_CAPABILITIES],
      shareTranscriptWords: true,
    });
    render(<ScriptHost />);
    await cut(1);
    expect(submitDocumentCommand).toHaveBeenCalled();
    expect(struck()).toEqual([]);
  });

  it("strikes none of a new transcript's renumbered words", async () => {
    render(<ScriptHost />);
    await cut(1);
    expect(struck()).toEqual(["two"]);
    const project = state().project!;
    act(() => {
      state().setProject({
        ...project,
        transcript: { utterances: words(1) },
      });
    });
    expect(struck()).toEqual([]);
  });

  it("strikes none after an Undo", async () => {
    vi.mocked(undoHistory).mockResolvedValue("h0" as HistoryEntryId);
    render(<ScriptHost />);
    await cut(1);
    expect(struck()).toEqual(["two"]);
    const project = state().project!;
    act(() =>
      useDawStore.setState({
        project: {
          ...project,
          history: { ...project.history!, can_undo: true },
        },
      }),
    );
    await act(async () => {
      await execute("history.undo", { expectedHeadId: "h1" });
    });
    expect(undoHistory).toHaveBeenCalled();
    expect(struck()).toEqual([]);
  });

  it("strikes none after Go back", async () => {
    vi.mocked(loadHistoryPreview).mockResolvedValue({
      entry_id: "h0",
      already_here: false,
      already_here_reason: null,
      project: state().project,
    } as never);
    vi.mocked(submitHistoryRestore).mockResolvedValue("h9" as HistoryEntryId);
    render(<ScriptHost />);
    await cut(1);
    allowUndo();
    expect(struck()).toEqual(["two"]);
    await act(async () => {
      await execute("history.preview", {
        entryId: "h0",
        label: "x",
        rowKey: "entry:h0",
      });
    });
    await act(async () => {
      await execute("history.goBack");
    });
    expect(submitHistoryRestore).toHaveBeenCalled();
    expect(struck()).toEqual([]);
  });

  it("leaves a muted word in the picked range as muted", async () => {
    const utterances = words(0);
    utterances[0]!.words![0]!.suppressed = true;
    seed(utterances);
    render(<ScriptHost />);
    await cut(0, 1);
    expect(screen.queryByRole("button", { name: /cut, muted/ })).toBeNull();
    expect(struck()).toEqual(["two"]);
  });

  it("strikes nothing for an applied mute", async () => {
    render(<ScriptHost />);
    pick(1);
    await act(async () => {
      await runRangeAction("mute");
    });
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    expect(struck()).toEqual([]);
  });

  it("strikes nothing for a cut of another target", async () => {
    render(<ScriptHost />);
    pick(1);
    const target = makeRangeTarget(
      state().project!,
      [{ start: 11, end: 11.4 }],
      ["host"],
    )!;
    await act(async () => {
      await runRangeAction("cut", target);
    });
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    expect(struck()).toEqual([]);
  });

  it("strikes none once the document fetch fails", async () => {
    render(<ScriptHost />);
    await cut(1);
    expect(struck()).toEqual(["two"]);
    await act(async () => {
      get.reject(new Error("offline"));
    });
    await waitFor(() => expect(struck()).toEqual([]));
  });
});

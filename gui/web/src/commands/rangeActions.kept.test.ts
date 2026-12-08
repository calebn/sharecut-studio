import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api/documentEdits";
import { makeRangeTarget } from "../edit/rangeSelection";
import { registerCutToast } from "../stage/edit/script/cutToast";
import { useDawStore } from "../state/dawStore";
import { noteReviewTransportFailure, resetHostReach } from "../state/hostReach";
import {
  COMMENTER_CAPABILITIES,
  clipRow,
  EDITOR_CAPABILITIES,
} from "../test/fixtures";
import { scriptUtterance, scriptWord, seedScript } from "../test/scriptHostKit";
import { runRangeAction } from "./rangeActions";
import {
  hasWaitingRangeEdit,
  resetWaitingRangeEditsForTests,
} from "./waitingRangeEdits";

vi.mock("../api/documentEdits", async (orig) => ({
  ...(await orig<typeof import("../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));

const onLine = Object.getOwnPropertyDescriptor(
  Object.getPrototypeOf(navigator),
  "onLine",
);

function setOnLine(value: boolean) {
  Object.defineProperty(navigator, "onLine", { value, configurable: true });
}

const toast = () => useDawStore.getState().feedbackToast?.message;

function seed(projectPath = "/tmp/ep", extra = {}) {
  seedScript({
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("a", 0, 10),
        scriptWord("glimpse", 1, 10.5),
        scriptWord("of", 2, 11),
      ]),
    ],
    project: {
      clips: {
        clip_count: 1,
        tracks: {
          host: [
            clipRow({
              id: "host-clip",
              track_id: "host",
              source_end: 200,
              timeline_end: 200,
            }),
          ],
        },
      },
    },
  });
  useDawStore.setState({
    projectPath,
    stage: "edit",
    projectEpoch: 1,
    rangeBusy: false,
    joinMutationInFlight: false,
    feedbackToast: null,
    ...extra,
  });
}

function selectWord() {
  useDawStore.setState({
    selection: {
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 1,
      endWordIndex: 1,
    },
  });
}

beforeEach(() => {
  vi.resetAllMocks();
  registerCutToast();
  resetWaitingRangeEditsForTests();
  resetHostReach();
  setOnLine(true);
  vi.mocked(submitDocumentCommand).mockResolvedValue({
    ok: true,
    queued: true,
    command_id: "c1",
  } as never);
});

afterEach(() => {
  if (onLine) Object.defineProperty(navigator, "onLine", onLine);
  else Reflect.deleteProperty(navigator, "onLine");
  resetHostReach();
});

describe("a cut or mute the server has not taken yet", () => {
  it("says it is kept, clears the selection and records the words", async () => {
    seed();
    selectWord();
    await runRangeAction("cut");
    expect(toast()).toBe(
      'Couldn\'t cut "glimpse" yet. Your cut is kept and will be sent again.',
    );
    expect(useDawStore.getState().selection).toBeNull();
    expect(hasWaitingRangeEdit("c1")).toBe(true);
  });

  it("says it sends when this device is back online", async () => {
    seed();
    selectWord();
    setOnLine(false);
    await runRangeAction("cut");
    expect(toast()).toBe(
      "Couldn't cut \"glimpse\" yet. Your cut is kept and sends when you're back online.",
    );
  });

  it("names a range and keeps its selection", async () => {
    seed();
    const { project } = useDawStore.getState();
    const target = makeRangeTarget(
      project!,
      [{ start: 10, end: 11 }],
      ["host"],
    )!;
    useDawStore.setState({ selection: { kind: "range", target } });
    setOnLine(false);
    await runRangeAction("cut");
    expect(toast()).toBe(
      "Couldn't cut this range yet. Your cut is kept and sends when you're back online.",
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "range",
      target,
    });
  });

  it("names a clip for a mute", async () => {
    seed();
    useDawStore.setState({
      selection: {
        kind: "clip",
        id: "host-clip",
        trackId: "host",
      },
    });
    const { project } = useDawStore.getState();
    const target = makeRangeTarget(
      project!,
      [{ start: 10, end: 11 }],
      ["host"],
    )!;
    await runRangeAction("mute", target);
    expect(toast()).toBe(
      "Couldn't mute this clip yet. Your mute is kept and will be sent again.",
    );
  });

  it("calls an Editor's offline cut a suggestion that sends when back online", async () => {
    seed("share:tok", {
      guestMode: "edit",
      shareCapabilities: EDITOR_CAPABILITIES,
    });
    selectWord();
    setOnLine(false);
    await runRangeAction("cut");
    expect(toast()).toBe(
      "Couldn't send your suggestion to cut \"glimpse\" yet. It's kept and sends when you're back online.",
    );
  });

  it("says a guest's suggestion sends when the host is back", async () => {
    seed("share:tok", {
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(() => Promise.reject(new Error("down"))),
    );
    noteReviewTransportFailure("tok");
    noteReviewTransportFailure("tok");
    selectWord();
    await runRangeAction("cut");
    expect(toast()).toBe(
      "Couldn't send your suggestion to cut \"glimpse\" yet. It's kept and sends when the host is back.",
    );
    vi.unstubAllGlobals();
  });

  it("says a commenter's mute is a suggestion", async () => {
    seed("share:tok", {
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    selectWord();
    await runRangeAction("mute");
    expect(toast()).toBe(
      "Couldn't send your suggestion to mute \"glimpse\" yet. It's kept and will be sent again.",
    );
  });

  it("keeps the selection when the reply has no command id", async () => {
    seed();
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      ok: true,
      queued: true,
    } as never);
    selectWord();
    await runRangeAction("cut");
    expect(useDawStore.getState().selection).not.toBeNull();
    expect(hasWaitingRangeEdit("c1")).toBe(false);
  });
});

import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../../../api/documentEdits";
import { execute } from "../../../commands/execute";
import { registerDawCommands } from "../../../commands/register";
import { useDawStore } from "../../../state/dawStore";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
  TWO_LANE_CLIPS,
} from "../../../test/scriptHostKit";
import type { AppliedEditRecord } from "../../../types/project";
import { EditActionBar } from "../EditActionBar";
import { ScriptHost } from "./ScriptHost";

vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));
vi.mock("../../../api/documentEdits", async (original) => ({
  ...(await original<object>()),
  submitDocumentCommand: vi.fn().mockResolvedValue({ type: "Applied" }),
}));

const wrote = vi.fn().mockResolvedValue(undefined);

const ownClipboard = () =>
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText: wrote },
  });

beforeEach(() => {
  registerDawCommands();
  vi.clearAllMocks();
  ownClipboard();
});

async function pickAcross() {
  const user = userEvent.setup();
  ownClipboard();
  seedScript({ project: { clips: TWO_LANE_CLIPS, timeline_duration_sec: 30 } });
  useDawStore.setState({ stage: "edit" });
  render(<ScriptHost />);
  await user.click(screen.getByRole("button", { name: "show" }));
  await user.keyboard("{Shift>}{ArrowRight>4/}{/Shift}");
  expect(useDawStore.getState().selection?.kind).toBe("range");
}

it("closes the gap when words of two speakers are cut", async () => {
  await pickAcross();
  await act(async () => {
    await execute("edit.delete");
  });
  const [call] = vi.mocked(submitDocumentCommand).mock.calls;
  expect(call?.[2]).toMatchObject({ mode: "ripple" });
});

it("says which other speaker a cut across two speakers took words from", async () => {
  await pickAcross();
  vi.mocked(submitDocumentCommand).mockImplementationOnce(async () => {
    const { project } = useDawStore.getState();
    if (!project) throw new Error("no project");
    const cut_speech = {
      tracks: [
        {
          speaker: "Tess",
          track_id: "third",
          words: [{ text: "no", timeline_start: 13 }],
        },
      ],
    };
    const record = { id: "cut", params: { mode: "ripple", cut_speech } };
    useDawStore.setState({
      project: {
        ...project,
        applied_edits: {
          ...project.applied_edits,
          records: [record as unknown as AppliedEditRecord],
        },
      },
    });
    return { type: "Applied" };
  });
  const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
  await act(async () => {
    await execute("edit.delete");
  });
  expect(announce.mock.calls.at(-1)?.[0]).toContain(
    "Also cut 1 word from Tess",
  );
});

it("leaves a gap once the cut is narrowed to one speaker, and closes up again when it is not", async () => {
  await pickAcross();
  render(<EditActionBar form="dock" root={null} />);
  const chip = () => {
    const found = document.querySelector<HTMLElement>("button.sys-scope");
    if (!found) throw new Error("no scope chip");
    return found;
  };
  const gap = () => within(chip()).queryByRole("img", { name: "Leave gap" });
  expect(gap()).toBeNull();
  await act(async () => chip().click());
  expect(gap()).not.toBeNull();
  await act(async () => chip().click());
  expect(gap()).toBeNull();
  await act(async () => chip().click());
  await act(async () => {
    await execute("edit.delete");
  });
  const [call] = vi.mocked(submitDocumentCommand).mock.calls;
  expect(call?.[2]).toMatchObject({ mode: "gap" });
});

it("copies the text of two speakers, a line for each", async () => {
  await pickAcross();
  await act(async () => {
    await execute("edit.copy");
  });
  expect(wrote).toHaveBeenCalledOnce();
  expect(wrote.mock.calls[0]?.[0].split("\n")).toHaveLength(2);
});

it("copies no word that was cut or muted", async () => {
  seedScript({
    project: { clips: TWO_LANE_CLIPS, timeline_duration_sec: 30 },
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("We", 0, 10),
        scriptWord("secret", 1, 10.5, {
          mappable: false,
          timeline_start: null,
          timeline_end: null,
        }),
        scriptWord("bleep", 2, 11, { ignored: true }),
        scriptWord("agree", 3, 11.5),
      ]),
    ],
  });
  useDawStore.setState({
    stage: "edit",
    selection: {
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 0,
      endWordIndex: 3,
    },
  });
  await execute("edit.copy");
  expect(wrote).toHaveBeenCalledExactlyOnceWith("We agree");
});

it("leaves no older text on the clipboard when every copied word is muted", async () => {
  seedScript({
    project: { clips: TWO_LANE_CLIPS, timeline_duration_sec: 30 },
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("bleep", 0, 10, { ignored: true }),
      ]),
    ],
  });
  useDawStore.setState({
    stage: "edit",
    selection: {
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 0,
      endWordIndex: 0,
    },
  });
  await execute("edit.copy");
  expect(wrote).toHaveBeenCalledExactlyOnceWith("");
});

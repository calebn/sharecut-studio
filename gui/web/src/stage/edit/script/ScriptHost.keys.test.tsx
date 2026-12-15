import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { registerPrimaryEditingCommands } from "../../../commands/editing";
import { clearRegisteredCommands } from "../../../commands/execute";
import { registerNavigationCommands } from "../../../commands/navigation";
import { seekTransport } from "../../../commands/seek";
import { makeRangeTarget } from "../../../edit/rangeSelection";
import { useDawKeymapListener } from "../../../keymap/listener";
import { useDawStore } from "../../../state/dawStore";
import { sampleTrack } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
  TWO_LANE_CLIPS,
} from "../../../test/scriptHostKit";
import { selectWord } from "../../../test/selectWord";
import type { EditBoundaryView, PendingEditView } from "../../../types/project";
import { ScriptHost } from "./ScriptHost";

vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));
vi.mock("../../../transcript/wordCorrection", () => ({
  submitWordCorrection: vi.fn(),
}));

const keymap = vi.fn();

beforeEach(() => {
  seedScript();
  keymap.mockReset();
});

describe("ScriptHost Escape order", () => {
  it("closes the field first, then clears the words, then the Find bar closes from its own field", async () => {
    window.addEventListener("keydown", keymap);
    render(<ScriptHost />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find in transcript" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "friends" }));
    await userEvent.keyboard("{F2}");
    expect(
      screen.getByRole("textbox", { name: "Fix text" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Clear selection" }),
    ).toBeNull();

    keymap.mockClear();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("textbox", { name: "Fix text" })).toBeNull();
    expect(screen.getByRole("search")).toBeInTheDocument();
    expect(useDawStore.getState().selection).not.toBeNull();
    expect(keymap).not.toHaveBeenCalled();

    await userEvent.keyboard("{Escape}");
    expect(useDawStore.getState().selection).toBeNull();
    expect(screen.getByRole("search")).toBeInTheDocument();
    expect(keymap).not.toHaveBeenCalled();

    await userEvent.click(screen.getByRole("searchbox", { name: "Find" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("search")).toBeNull();
    window.removeEventListener("keydown", keymap);
  });

  it("clears the selected word through the visible command and returns keyboard focus", async () => {
    registerPrimaryEditingCommands();
    const user = userEvent.setup();
    render(<ScriptHost />);
    const clear = () =>
      screen.queryByRole("button", { name: "Clear selection" });
    expect(clear()).toBeNull();

    await selectWord(user, screen.getByRole("button", { name: "friends" }));
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "transcriptRange",
    });
    const action = clear();
    expect(action).toBeInTheDocument();
    action?.focus();
    await user.keyboard("{Enter}");

    expect(useDawStore.getState().selection).toBeNull();
    expect(screen.getByRole("button", { name: "friends" })).toHaveFocus();
    expect(clear()).toBeNull();
  });

  it("shows Clear selection for words drawn across two tracks", async () => {
    registerPrimaryEditingCommands();
    seedScript({ project: { clips: TWO_LANE_CLIPS } });
    const user = userEvent.setup();
    render(<ScriptHost />);
    await user.click(screen.getByRole("button", { name: "friends" }));
    await user.keyboard(
      "{Shift>}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{/Shift}",
    );
    expect(useDawStore.getState().selection?.kind).toBe("range");
    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(useDawStore.getState().selection).toBeNull();
    expect(document.activeElement).toHaveClass("sys-script-word");
  });

  it("shows Clear selection for a range drawn on the timeline over spoken words, and pressing it moves focus into the Script", async () => {
    registerPrimaryEditingCommands();
    seedScript({ project: { clips: TWO_LANE_CLIPS } });
    const { project } = useDawStore.getState();
    const range = project
      ? makeRangeTarget(project, [{ start: 10, end: 14 }], ["host", "guest"])
      : null;
    expect(range).not.toBeNull();
    const user = userEvent.setup();
    render(
      <>
        <button type="button">Timeline</button>
        <ScriptHost />
      </>,
    );
    screen.getByRole("button", { name: "Timeline" }).focus();
    act(() => {
      if (range)
        useDawStore
          .getState()
          .setSelection({ kind: "range", target: range }, null);
    });
    await user.click(screen.getByRole("button", { name: "Clear selection" }));
    expect(useDawStore.getState().selection).toBeNull();
    expect(document.activeElement).toHaveClass("sys-script-word");
  });
});

const boundary = {
  id: "eb:c1:c2",
  track_id: "host",
  left_clip_id: "c1",
  right_clip_id: "c2",
  timeline_join_sec: 12.5,
  has_cutaway: true,
  cutaway_source_start: 12.5,
  cutaway_source_end: 14,
  cutaway_word_ids: [
    {
      track_id: "host",
      source_id: null,
      word_index: -3,
      text: "uh",
      start: 12.5,
      end: 12.9,
    },
  ],
} as unknown as EditBoundaryView;

const suggestion = {
  id: "p1",
  track_id: "host",
  type: "remove",
  author: "share:abc",
  source_start: 13,
  source_end: 13.6,
  applied: false,
} as unknown as PendingEditView;

function Keys() {
  useDawKeymapListener();
  return null;
}

describe("ScriptHost Space", () => {
  const togglePlaying = vi.fn();
  const original = useDawStore.getState().togglePlaying;

  beforeEach(() => {
    clearRegisteredCommands();
    registerNavigationCommands();
    togglePlaying.mockReset();
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("Welcome", 0, 12),
          scriptWord("friends", 3, 12.5),
          scriptWord("again", 4, 13.2),
        ]),
      ],
      project: {
        tracks: [
          sampleTrack({ id: "host", speaker: "Maya" }),
          sampleTrack({ id: "guest", speaker: "Anneke" }),
        ],
        clips: TWO_LANE_CLIPS,
        edit_boundaries: [boundary],
        pending_edits: [suggestion],
      },
    });
    useDawStore.setState({ stage: "edit", togglePlaying });
    vi.mocked(seekTransport).mockClear();
  });

  afterEach(() => {
    useDawStore.setState({ togglePlaying: original });
    clearRegisteredCommands();
  });

  it.each([
    ["a clicked word", () => screen.getByRole("button", { name: /^friends/ })],
    [
      "a suggestion run",
      () => screen.getByRole("button", { name: /^Suggested cut/ }),
    ],
    [
      "a cut pill",
      () => screen.getByRole("button", { name: /^Cut, .* removed$/ }),
    ],
    [
      "a margin time",
      () =>
        screen.getAllByRole("button", {
          name: /^Go to /,
        })[0] as HTMLElement,
    ],
    [
      "a margin speaker",
      () =>
        screen.getAllByRole("button", {
          name: /Maya, change speaker/,
        })[0] as HTMLElement,
    ],
  ])(
    "Space on %s plays and pauses and keeps the selection",
    async (name, target) => {
      const user = userEvent.setup();
      render(
        <>
          <Keys />
          <ScriptHost />
        </>,
      );
      if (name === "a clicked word") await user.click(target());
      else target().focus();
      const focused = target();
      expect(focused).toHaveFocus();
      const selection = useDawStore.getState().selection;
      const seeks = vi.mocked(seekTransport).mock.calls.length;

      await user.keyboard(" ");
      expect(togglePlaying).toHaveBeenCalledTimes(1);
      await user.keyboard(" ");
      expect(togglePlaying).toHaveBeenCalledTimes(2);

      expect(focused).toHaveFocus();
      expect(useDawStore.getState().selection).toEqual(selection);
      expect(vi.mocked(seekTransport).mock.calls).toHaveLength(seeks);
      expect(screen.queryByRole("menu")).toBeNull();
      expect(screen.queryByRole("dialog")).toBeNull();
    },
  );

  it("Enter on an unselected word still selects and seeks", async () => {
    const user = userEvent.setup();
    render(
      <>
        <Keys />
        <ScriptHost />
      </>,
    );
    screen.getByRole("button", { name: "friends" }).focus();
    await user.keyboard("{Enter}");
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "transcriptRange",
    });
    expect(seekTransport).toHaveBeenCalled();
    expect(togglePlaying).not.toHaveBeenCalled();
  });
});

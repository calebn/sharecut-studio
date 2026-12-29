import { render, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { SpeakerPopover } from "../stages/edit/SpeakerPopover";
import { useDawStore } from "../state/dawStore";
import { RenameProjectPopover } from "../system/RenameProjectPopover";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { useDawKeymapListener } from "./listener";

vi.mock("../commands/execute", async (original) => {
  const actual = await original<typeof import("../commands/execute")>();
  return { ...actual, execute: vi.fn(async () => ({ status: "ok" })) };
});

const anchor = createRef<HTMLButtonElement>();
const ran = () => vi.mocked(execute).mock.calls.map(([id]) => id);

function Page({ card }: { card: "speaker" | "rename" }) {
  useDawKeymapListener();
  return (
    <>
      <button type="button" ref={anchor}>
        anchor
      </button>
      {card === "speaker" ? (
        <SpeakerPopover
          people={[
            { id: "t1", name: "Maya", colorIndex: 0 },
            { id: "t2", name: "Sam", colorIndex: 1 },
          ]}
          currentId="t1"
          anchorRef={anchor}
          onPick={vi.fn()}
          onRename={vi.fn()}
          onClose={vi.fn()}
        />
      ) : (
        <RenameProjectPopover
          open
          name="x"
          anchorRef={anchor}
          onRename={vi.fn()}
          onClose={vi.fn()}
        />
      )}
    </>
  );
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate("/tmp/keymap-cards", {
    ...minimalProject(),
    tracks: [sampleTrack({ id: "t1" })],
  });
  useDawStore.setState({
    stage: "edit",
    selection: { kind: "track", trackId: "t1" },
  });
  vi.mocked(execute).mockClear();
});

afterEach(() => {
  clearRegisteredCommands();
  useDawStore.setState({ selection: null });
});

it.each(["m", "s", "b", "{Backspace}", "{Delete}"])(
  "%s on the Speaker card does nothing to the selected track",
  async (key) => {
    render(<Page card="speaker" />);
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-speaker-panel"),
      ).not.toBeNull(),
    );
    await userEvent.setup().keyboard(key);
    expect(ran()).toEqual([]);
    // On the page behind, the same key still means the track.
    anchor.current?.focus();
    await userEvent.setup().keyboard("m");
    expect(ran()).toEqual(["edit.mute"]);
  },
);

it("Backspace on the Rename card's Cancel keeps the track", async () => {
  render(<Page card="rename" />);
  await waitFor(() => expect(document.activeElement?.tagName).toBe("INPUT"));
  const user = userEvent.setup();
  await user.tab();
  await user.keyboard("{Backspace}");
  expect(ran()).toEqual([]);
});

it.each([
  ["{F8}", "feedback.focusToast"],
  ["?", "ui.toggleCommandPalette"],
])("%s works from a card too", async (key, command) => {
  useDawStore.getState().announceStatus("Removed Chapter 1");
  render(<Page card="speaker" />);
  await waitFor(() =>
    expect(
      document.activeElement?.closest(".sys-speaker-panel"),
    ).not.toBeNull(),
  );
  await userEvent.setup().keyboard(key);
  expect(ran()).toEqual([command]);
});

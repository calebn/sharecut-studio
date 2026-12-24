import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { redoHistory, undoHistory } from "../api";
import { playPendingPreview } from "../audio/pendingPreview";
import { startBounce } from "../commands/bounceRunnerHandle";
import { registerComposerFocus } from "../commands/composerFocus";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerFocusedClipHandle } from "../commands/focusedClipHandle";
import { registerDawCommands } from "../commands/register";
import { offerStageHandoff } from "../commands/stageHandoff";
import { makeRangeTarget } from "../edit/rangeSelection";
import { AskDialog } from "../feedback/AskDialog";
import { askConfirm } from "../feedback/ask";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { setRoomKeys } from "../state/roomKeys";
import { RECORD_NO_PLAYER_REASON } from "../state/transportAvailability";
import { Player } from "../system/Player";
import { setChrome } from "../test/chrome";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import { BottomSheet } from "../ui/BottomSheet";
import { Dialog } from "../ui/Dialog";
import { Menu, MenuItem } from "../ui/Menu";
import { keymapHandoff } from "../ui/modalGate";
import { Toast } from "../ui/Toast";
import { ApiError } from "../utils/apiError";
import { useDawKeymapListener } from "./listener";
import { _resetKeymapOverridesForTests, setKeymapOverride } from "./remaps";

const actualExecute = (
  await vi.importActual<typeof import("../commands/execute")>(
    "../commands/execute",
  )
).execute;

vi.mock("../commands/execute", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../commands/execute")>();
  return { ...actual, execute: vi.fn(actual.execute) };
});

vi.mock("../ui/modalGate", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../ui/modalGate")>();
  return { ...actual, keymapHandoff: vi.fn(actual.keymapHandoff) };
});

vi.mock("../commands/bounceRunnerHandle", () => ({
  startBounce: vi.fn(async () => ({ status: "ok" })),
}));
vi.mock("../audio/pendingPreview", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../audio/pendingPreview")>()),
  playPendingPreview: vi.fn(async () => ({ status: "ok" })),
}));
vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
  redoHistory: vi.fn(async () => null),
}));

function KeymapHost() {
  useDawKeymapListener();
  return (
    <>
      <button type="button">Boundary button</button>
      <button type="button" data-space-plays="">
        Script word
      </button>
      <div data-testid="canvas">Timeline canvas</div>
    </>
  );
}

let disposeHandle: (() => void) | null = null;

beforeEach(() => {
  vi.mocked(execute).mockClear();
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate("/tmp/keymap-project", minimalProject());
});

afterEach(() => {
  vi.mocked(execute).mockImplementation(actualExecute);
  _resetKeymapOverridesForTests();
  useDawStore.setState({ selection: null, stage: "edit" });
  disposeHandle?.();
  disposeHandle = null;
  clearRegisteredCommands();
});

it("opens transcript Find for a host but leaves Mod+F to the browser for a Viewer", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  const modF = { key: "f", code: "KeyF", ctrlKey: true };

  expect(fireEvent.keyDown(canvas, modF)).toBe(false);
  await waitFor(() =>
    expect(useDawStore.getState().chrome.transcriptFindReplaceOpen).toBe(true),
  );

  useDawStore
    .getState()
    .hydrate("share:viewer", minimalProject(), "view", ["play", "view"]);
  expect(fireEvent.keyDown(canvas, modF)).toBe(true);
  expect(useDawStore.getState().chrome.transcriptFindReplaceOpen).toBe(false);
});

it("leaves Escape to an open modal dialog instead of also clearing the selection", async () => {
  const user = userEvent.setup();
  const onClose = vi.fn();
  useDawStore.setState({ selection: { kind: "chapter", id: "c1", time: 1 } });
  const { rerender } = render(
    <>
      <KeymapHost />
      <Dialog open title="Remove track?" onClose={onClose}>
        <p>Remove it?</p>
      </Dialog>
    </>,
  );
  await user.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
  expect(useDawStore.getState().selection).not.toBeNull();

  rerender(
    <>
      <KeymapHost />
      <Dialog open={false} title="Remove track?" onClose={onClose}>
        <p>Remove it?</p>
      </Dialog>
    </>,
  );
  fireEvent.keyDown(screen.getByTestId("canvas"), { key: "Escape" });
  await waitFor(() =>
    expect(vi.mocked(execute)).toHaveBeenCalledWith(
      "edit.clearSelection",
      expect.anything(),
      expect.anything(),
    ),
  );
});

it("leaves Escape to an open sheet instead of also clearing the selection", async () => {
  const user = userEvent.setup();
  const onClose = vi.fn();
  useDawStore.setState({ selection: { kind: "chapter", id: "c1", time: 1 } });
  render(
    <>
      <KeymapHost />
      <BottomSheet
        open
        onClose={onClose}
        backgroundPolicy="interactive"
        title="Inspector"
      >
        <button type="button">Inspector field</button>
      </BottomSheet>
    </>,
  );
  await user.keyboard("{Escape}");
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
  expect(useDawStore.getState().selection).not.toBeNull();
});

it("gives a focused button native Space activation but keeps canvas Space for transport", async () => {
  const user = userEvent.setup();
  render(<KeymapHost />);
  const button = screen.getByRole("button", { name: "Boundary button" });
  button.focus();
  await user.keyboard(" ");
  await user.keyboard("{Enter}");
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
  fireEvent.keyDown(screen.getByTestId("canvas"), { key: " ", code: "Space" });
  await waitFor(() =>
    expect(vi.mocked(execute)).toHaveBeenCalledWith(
      "transport.togglePlay",
      expect.anything(),
      expect.objectContaining({ skipWhen: true }),
    ),
  );
});

it("keeps Up and Down on a focused Kind segment and every arrow on a radio, so the selected track does not move", async () => {
  const user = userEvent.setup();
  useDawStore.getState().hydrate(
    "/tmp/keymap-project",
    minimalProject({
      tracks: [
        sampleTrack({ id: "a" }),
        sampleTrack({ id: "b" }),
        sampleTrack({ id: "c" }),
      ],
    }),
  );
  useDawStore.setState({ selection: { kind: "track", trackId: "b" } });
  render(
    <>
      <KeymapHost />
      <div className="ui-segmented" role="group" aria-label="Kind">
        <button type="button" aria-pressed="false">
          Voice
        </button>
      </div>
      <div role="radiogroup" aria-label="Person">
        <button type="button" role="radio" aria-checked="false">
          Maya
        </button>
      </div>
    </>,
  );
  const moved = () =>
    vi
      .mocked(execute)
      .mock.calls.filter(
        ([id]) => id === "track.moveUp" || id === "track.moveDown",
      );
  screen.getByRole("button", { name: "Voice" }).focus();
  await user.keyboard("{ArrowUp}{ArrowDown}");
  screen.getByRole("radio", { name: "Maya" }).focus();
  await user.keyboard("{ArrowUp}{ArrowDown}{ArrowLeft}{ArrowRight}");
  expect(vi.mocked(execute)).not.toHaveBeenCalled();

  screen.getByRole("button", { name: "Voice" }).focus();
  await user.keyboard("{ArrowRight}");
  await waitFor(() =>
    expect(vi.mocked(execute)).toHaveBeenCalledWith(
      "navigation.nudgePlayheadForward",
      expect.anything(),
      expect.anything(),
    ),
  );

  fireEvent.keyDown(screen.getByTestId("canvas"), { key: "ArrowDown" });
  await waitFor(() => expect(moved()).toHaveLength(1));
});

it("leaves the scroll keys to a focused toast message that scrolls, so the selected track does not move", async () => {
  vi.spyOn(Element.prototype, "scrollHeight", "get").mockReturnValue(126);
  vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(107);
  useDawStore.getState().hydrate(
    "/tmp/keymap-project",
    minimalProject({
      tracks: [
        sampleTrack({ id: "a" }),
        sampleTrack({ id: "b" }),
        sampleTrack({ id: "c" }),
      ],
    }),
  );
  useDawStore.setState({ selection: { kind: "track", trackId: "b" } });
  render(
    <>
      <KeymapHost />
      <Toast toast={{ id: 1, message: "Long failure" }} onDismiss={vi.fn()} />
    </>,
  );
  const message = screen.getByRole("group", { name: "Long failure" });
  message.focus();

  for (const key of [
    "ArrowUp",
    "ArrowDown",
    "PageUp",
    "PageDown",
    "Home",
    "End",
    " ",
  ]) {
    const notPrevented = fireEvent.keyDown(message, {
      key,
      code: key === " " ? "Space" : key,
    });
    expect(notPrevented, `${key} is left to the browser`).toBe(true);
  }
  await act(() => new Promise((resolve) => setTimeout(resolve, 0)));
  expect(execute).not.toHaveBeenCalled();

  setKeymapOverride("transcript.findReplace", ["End"]);
  for (const [init, id] of [
    [{ key: "ArrowLeft" }, "navigation.nudgePlayheadBack"],
    [{ key: "ArrowRight" }, "navigation.nudgePlayheadForward"],
    [{ key: " ", code: "Space", shiftKey: true }, "edit.hear"],
    [{ key: "End", ctrlKey: true }, "transcript.findReplace"],
    [{ key: "k", code: "KeyK" }, "transport.stop"],
  ] as const) {
    vi.mocked(execute).mockClear();
    fireEvent.keyDown(message, init);
    await waitFor(() =>
      expect(execute, id).toHaveBeenCalledWith(
        id,
        expect.anything(),
        expect.anything(),
      ),
    );
  }
});

it("consumes a denied focused fade arrow without moving the playhead", async () => {
  useDawStore.getState().hydrate("share:readonly", minimalProject());
  useDawStore.getState().setPlayheadSec(1);
  const run = vi.fn(() => ({ status: "ok" as const }));
  disposeHandle = registerFocusedClipHandle({
    kind: "fade",
    run,
    cancel: vi.fn(),
  });
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  const event = new KeyboardEvent("keydown", {
    key: "ArrowRight",
    code: "ArrowRight",
    bubbles: true,
    cancelable: true,
  });

  await act(async () => {
    fireEvent(canvas, event);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });

  expect(event.defaultPrevented).toBe(true);
  expect(execute).toHaveBeenCalledWith(
    "edit.setClipFade",
    { phase: "nudge", direction: 1, shift: false, held: false },
    expect.objectContaining({ skipWhen: true }),
  );
  expect(run).not.toHaveBeenCalled();
  expect(useDawStore.getState().playheadSec).toBe(1);
});

/** The app shortcuts the verifier pressed behind an open confirm (#1031). */
const SHORTCUTS = [
  {
    label: "Mod+Z",
    init: { key: "z", code: "KeyZ", metaKey: true, ctrlKey: true },
    id: "history.undo",
  },
  {
    label: "Mod+Shift+Z",
    init: {
      key: "Z",
      code: "KeyZ",
      metaKey: true,
      ctrlKey: true,
      shiftKey: true,
    },
    id: "history.redo",
  },
  {
    label: "Space",
    init: { key: " ", code: "Space" },
    id: "transport.togglePlay",
  },
  {
    label: "Delete",
    init: { key: "Delete", code: "Delete" },
    id: "track.remove",
  },
] as const;

it("holds every app shortcut while an in-app confirm is open, and hands them back once it closes", async () => {
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  showHistory({ can_undo: true, can_redo: true });
  useDawStore.setState({ selection: { kind: "track", trackId: "guest" } });
  render(
    <>
      <KeymapHost />
      <AskDialog />
    </>,
  );
  const canvas = screen.getByTestId("canvas");
  let answer!: Promise<boolean>;
  act(() => {
    answer = askConfirm({
      title: "Remove the guest track?",
      message: "Its clips go too.",
      keepLabel: "Keep track",
      actionLabel: "Remove track",
      danger: true,
    });
  });
  await screen.findByRole("dialog", { name: "Remove the guest track?" });

  for (const { init } of SHORTCUTS) {
    await act(async () => {
      fireEvent.keyDown(canvas, init);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
  expect(
    screen.getByRole("dialog", { name: "Remove the guest track?" }),
  ).toBeInTheDocument();

  await userEvent.setup().keyboard("{Escape}");
  await expect(answer).resolves.toBe(false);
  expect(screen.queryByRole("dialog")).toBeNull();

  for (const { init, id } of SHORTCUTS) {
    vi.mocked(execute).mockClear();
    fireEvent.keyDown(canvas, init);
    await waitFor(() =>
      expect(vi.mocked(execute)).toHaveBeenCalledWith(
        id,
        expect.anything(),
        expect.objectContaining({ skipWhen: true }),
      ),
    );
  }
});

it("keeps native typing in a dialog's text field while the app shortcuts are held", async () => {
  const user = userEvent.setup();
  const field = createRef<HTMLInputElement>();
  render(
    <>
      <KeymapHost />
      <Dialog open title="Link audio" onClose={vi.fn()} initialFocusRef={field}>
        <input ref={field} aria-label="File path" />
      </Dialog>
    </>,
  );
  const input = await screen.findByRole("textbox", { name: "File path" });
  await waitFor(() => expect(input).toHaveFocus());
  await user.keyboard("a b{Backspace}{Delete}c");
  await user.keyboard("{Control>}z{/Control}");
  expect(input).toHaveValue("a c");
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
});

it("lets through only the shortcuts the open modal hands on: C drops a marker", async () => {
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  useDawStore.setState({ stage: "record" });
  const { rerender } = render(
    <>
      <KeymapHost />
      <Dialog
        open
        title="Record room"
        onClose={vi.fn()}
        shortcuts={["record.marker"]}
      >
        <p>Recording</p>
      </Dialog>
    </>,
  );
  const canvas = screen.getByTestId("canvas");
  fireEvent.keyDown(canvas, { key: "c", code: "KeyC" });
  await waitFor(() =>
    expect(vi.mocked(execute)).toHaveBeenCalledWith(
      "record.marker",
      expect.anything(),
      expect.anything(),
    ),
  );
  expect(vi.mocked(execute)).not.toHaveBeenCalledWith(
    "edit.mute",
    expect.anything(),
    expect.anything(),
  );

  // A confirm over the Record room holds M too.
  vi.mocked(execute).mockClear();
  rerender(
    <>
      <KeymapHost />
      <Dialog
        open
        title="Record room"
        onClose={vi.fn()}
        shortcuts={["record.marker"]}
      >
        <p>Recording</p>
      </Dialog>
      <Dialog open title="Leave the room?" onClose={vi.fn()}>
        <p>Leave?</p>
      </Dialog>
    </>,
  );
  await act(async () => {
    fireEvent.keyDown(canvas, { key: "c", code: "KeyC" });
    fireEvent.keyDown(canvas, {
      key: "z",
      code: "KeyZ",
      metaKey: true,
      ctrlKey: true,
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
});

const GATED_DIALOGS = [
  { title: "Commands and shortcuts", flag: "commandPaletteOpen" },
] as const;

it.each(GATED_DIALOGS)(
  "holds the keymap behind the $title dialog through the one gate, with no store flag",
  async ({ title }) => {
    vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
    const { rerender } = render(
      <>
        <KeymapHost />
        <Dialog open title={title} onClose={vi.fn()}>
          <p>Body</p>
        </Dialog>
      </>,
    );
    const canvas = screen.getByTestId("canvas");
    await act(async () => {
      fireEvent.keyDown(canvas, { key: " ", code: "Space" });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(vi.mocked(execute)).not.toHaveBeenCalled();

    rerender(
      <>
        <KeymapHost />
        <Dialog open={false} title={title} onClose={vi.fn()}>
          <p>Body</p>
        </Dialog>
      </>,
    );
    fireEvent.keyDown(canvas, { key: " ", code: "Space" });
    await waitFor(() =>
      expect(vi.mocked(execute)).toHaveBeenCalledWith(
        "transport.togglePlay",
        expect.anything(),
        expect.anything(),
      ),
    );
  },
);

it("ignores the dialog open flags in the store: only a mounted overlay holds the keymap", async () => {
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  setChrome({
    commandPaletteOpen: true,
    helpDialogOpen: true,
  });
  render(<KeymapHost />);
  fireEvent.keyDown(screen.getByTestId("canvas"), { key: " ", code: "Space" });
  await waitFor(() => expect(vi.mocked(execute)).toHaveBeenCalled());
  setChrome({
    commandPaletteOpen: false,
    helpDialogOpen: false,
  });
});

it("holds the keymap while a menu is open", async () => {
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  const user = userEvent.setup();
  render(
    <>
      <KeymapHost />
      <Menu
        open
        onOpenChange={vi.fn()}
        label="Test menu"
        trigger={(t) => (
          <button type="button" ref={t.ref} onClick={t.onClick}>
            Open
          </button>
        )}
      >
        <MenuItem>One</MenuItem>
      </Menu>
    </>,
  );
  await screen.findByRole("menu", { name: "Test menu" });
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), {
      key: " ",
      code: "Space",
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(vi.mocked(execute)).not.toHaveBeenCalled();
  await user.keyboard("{Escape}");
});

async function pressOnCanvas(key: string, code: string): Promise<string[]> {
  vi.mocked(execute).mockClear();
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), { key, code });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return vi.mocked(execute).mock.calls.map(([id]) => id);
}

it("deletes the clip on Backspace on Edit and runs nothing on Review", async () => {
  render(<KeymapHost />);
  useDawStore.setState({ stage: "review", reviewSection: "queue" });
  expect(await pressOnCanvas("Backspace", "Backspace")).toEqual([]);
  useDawStore.setState({ stage: "edit" });
  expect(await pressOnCanvas("Backspace", "Backspace")).toEqual([
    "edit.delete",
  ]);
});

it("drops a marker on C on the Record stage and mutes the track on M with no room open", async () => {
  render(<KeymapHost />);
  useDawStore.setState({ stage: "record" });
  expect(await pressOnCanvas("c", "KeyC")).toEqual(["record.marker"]);
  useDawStore.setState({ stage: "edit" });
  expect(await pressOnCanvas("m", "KeyM")).toEqual(["edit.mute"]);
});

async function pressModZ(shiftKey: boolean) {
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), {
      key: shiftKey ? "Z" : "z",
      code: "KeyZ",
      metaKey: true,
      ctrlKey: true,
      shiftKey,
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function showHistory(history: { can_undo: boolean; can_redo: boolean }) {
  const project = minimalProject();
  useDawStore.getState().hydrate("/tmp/keymap-project", {
    ...project,
    history: {
      ...project.history,
      head_id: "head-1" as typeof project.history.head_id,
      ...history,
    },
  });
}

it("Mod+C copies the selection but stays native inside a text field", async () => {
  render(
    <>
      <KeymapHost />
      <input aria-label="Fix text" />
    </>,
  );
  const copy = async (target: HTMLElement) => {
    vi.mocked(execute).mockClear();
    vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
    await act(async () => {
      fireEvent.keyDown(target, {
        key: "c",
        code: "KeyC",
        metaKey: true,
        ctrlKey: true,
      });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    return vi.mocked(execute).mock.calls.map(([id]) => id);
  };
  expect(await copy(screen.getByTestId("canvas"))).toEqual(["edit.copy"]);
  expect(await copy(screen.getByRole("textbox", { name: "Fix text" }))).toEqual(
    [],
  );
});

it("Mod+Z with nothing to undo does not send the command (#2168)", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockClear();
  showHistory({ can_undo: false, can_redo: false });
  await pressModZ(false);
  expect(undoHistory).not.toHaveBeenCalled();
  showHistory({ can_undo: true, can_redo: false });
  await pressModZ(false);
  expect(undoHistory).toHaveBeenCalledTimes(1);
});

it("Mod+Z with nothing to undo is a quiet status that clears in 2 s, not an error", async () => {
  render(<KeymapHost />);
  showHistory({ can_undo: false, can_redo: false });
  useDawStore.setState({ feedbackToast: null });
  await pressModZ(false);
  const toast = useDawStore.getState().feedbackToast;
  expect(toast?.message).toBe("Nothing to undo");
  expect(toast?.tone).not.toBe("error");
  expect(toast?.dwellMs).toBe(2000);
});

it("Mod+Z with no project open stays silent", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockClear();
  useDawStore.setState({ project: null, statusAnnouncement: "" });
  await pressModZ(false);
  expect(undoHistory).not.toHaveBeenCalled();
  expect(useDawStore.getState().statusAnnouncement).toBe("");
});

it("Mod+Z tells an Editor there is nothing of theirs to undo, without sending it", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockClear();
  showHistory({ can_undo: false, can_redo: false });
  useDawStore.setState({
    projectPath: "share:tok",
    guestMode: "edit",
    shareCapabilities: ["view", "play", "comment", "edit"],
  });
  await pressModZ(false);
  expect(undoHistory).not.toHaveBeenCalled();
  expect(useDawStore.getState().statusAnnouncement).toBe(
    "There is nothing of yours to undo.",
  );
});

it("Mod+Shift+Z with nothing to redo does not send the command (#2168)", async () => {
  render(<KeymapHost />);
  vi.mocked(redoHistory).mockClear();
  showHistory({ can_undo: true, can_redo: false });
  await pressModZ(true);
  expect(redoHistory).not.toHaveBeenCalled();
  showHistory({ can_undo: true, can_redo: true });
  await pressModZ(true);
  expect(redoHistory).toHaveBeenCalledTimes(1);
});

it("Mod+Z still sends while an edit's save is in flight (#2168)", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockClear();
  showHistory({ can_undo: false, can_redo: false });
  let landed!: () => void;
  const save = trackEditSave(
    "/tmp/keymap-project",
    new Promise<void>((resolve) => {
      landed = resolve;
    }),
  );
  await pressModZ(false);
  expect(undoHistory).not.toHaveBeenCalled();
  landed();
  await save;
  await waitFor(() => expect(undoHistory).toHaveBeenCalledTimes(1));
});

it("Mod+Z tells a refused Undo once and leaves nothing unhandled", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockReset();
  vi.mocked(undoHistory).mockRejectedValueOnce(
    new ApiError(
      "There is nothing of yours to undo. The latest change is someone else's.",
      "nothing_of_yours_to_undo",
      400,
    ),
  );
  showHistory({ can_undo: true, can_redo: false });
  await pressModZ(false);
  expect(undoHistory).toHaveBeenCalledTimes(1);
  expect(useDawStore.getState().statusAnnouncement).toBe(
    "There is nothing of yours to undo. The latest change is someone else's.",
  );
});

it("Mod+Z announces an Undo that failed outright instead of dropping it", async () => {
  render(<KeymapHost />);
  vi.mocked(undoHistory).mockReset();
  vi.mocked(undoHistory).mockRejectedValueOnce(
    new ApiError("Server unavailable", "internal_error", 503),
  );
  showHistory({ can_undo: true, can_redo: false });
  await pressModZ(false);
  expect(useDawStore.getState().statusAnnouncement).toBe(
    "Undo failed: Server unavailable",
  );
});

async function press(
  target: Element,
  init: KeyboardEventInit & { key: string },
): Promise<string[]> {
  vi.mocked(execute).mockClear();
  vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  await act(async () => {
    fireEvent.keyDown(target, init);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  return vi.mocked(execute).mock.calls.map(([id]) => id);
}

it.each([
  ["view", ["view", "play"], false],
  ["comment", ["view", "play", "comment", "suggest"], false],
  ["edit", ["view", "play", "comment", "edit"], true],
])(
  "M on a %s link runs Mute only where the link has a timeline, and says nothing where it has none",
  async (guestMode, shareCapabilities, runs) => {
    render(<KeymapHost />);
    useDawStore.setState({
      projectPath: "share:tok",
      guestMode,
      shareCapabilities,
      stage: "review",
      statusAnnouncement: "",
    });
    expect(await press(document.body, { key: "m" })).toEqual(
      runs ? ["edit.mute"] : [],
    );
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  },
);

describe("Escape and the message", () => {
  beforeEach(() => {
    render(<KeymapHost />);
    useDawStore.setState({ selection: null, followingClientId: null });
    useDawStore.getState().announceStatus("Saved");
  });

  it("dismisses the newest message when nothing is selected or followed", async () => {
    expect(await press(document.body, { key: "Escape" })).toEqual([
      "feedback.dismiss",
    ]);
  });

  it("clears a selection first, and leaves the message for the next press", async () => {
    useDawStore.setState({ selection: { kind: "track", trackId: "t1" } });
    expect(await press(document.body, { key: "Escape" })).toEqual([
      "edit.clearSelection",
    ]);
  });

  it("stops following before it dismisses the message", async () => {
    useDawStore.setState({ followingClientId: "peer" });
    expect(await press(document.body, { key: "Escape" })).toEqual([
      "presence.unfollow",
    ]);
  });

  it("runs nothing with no message up", async () => {
    useDawStore.setState({ feedbackToast: null });
    expect(await press(document.body, { key: "Escape" })).toEqual([]);
  });

  it("does nothing in a text field", async () => {
    const field = document.createElement("textarea");
    document.body.append(field);
    expect(await press(field, { key: "Escape" })).toEqual([]);
    field.remove();
  });
});

describe("Q focuses the Review composer", () => {
  let focused: ReturnType<typeof vi.fn<() => boolean>>;
  let release: () => void;
  const enter = (
    guestMode: "view" | "comment" | "edit" | null,
    shareCapabilities: string[] | null,
    over: Record<string, unknown> = {},
  ) =>
    useDawStore.setState({
      projectPath: guestMode === null ? "/tmp/keymap-project" : "share:tok",
      guestMode,
      shareCapabilities,
      stage: "review",
      shellBreakpoint: "desktop",
      handheldLandscape: false,
      ...over,
    });
  beforeEach(() => {
    focused = vi.fn(() => true);
    release = registerComposerFocus(focused);
    render(<KeymapHost />);
  });
  afterEach(() => release());

  it.each([
    ["a Commenter", "comment", ["view", "play", "comment", "suggest"]],
    ["an Editor", "edit", ["view", "play", "comment", "edit"]],
  ] as const)(
    "focuses the field for %s, and leaves the key unprevented",
    async (_n, mode, caps) => {
      enter(mode, [...caps]);
      const event = new KeyboardEvent("keydown", {
        key: "q",
        bubbles: true,
        cancelable: true,
      });
      await act(async () => {
        document.body.dispatchEvent(event);
      });
      expect(focused).toHaveBeenCalledOnce();
      expect(event.defaultPrevented).toBe(false);
    },
  );

  it.each([
    ["a Viewer", () => enter("view", ["view", "play"])],
    [
      "an Editor on Edit",
      () =>
        enter("edit", ["view", "play", "comment", "edit"], { stage: "edit" }),
    ],
    [
      "a phone",
      () =>
        enter("comment", ["view", "play", "comment"], {
          shellBreakpoint: "phone",
        }),
    ],
    [
      "a handheld phone held sideways",
      () =>
        enter("comment", ["view", "play", "comment"], {
          shellBreakpoint: "tablet",
          handheldLandscape: true,
        }),
    ],
    ["the host", () => enter(null, null)],
  ] as const)("does nothing for %s", async (_n, setUp) => {
    setUp();
    await press(document.body, { key: "q" });
    expect(focused).not.toHaveBeenCalled();
  });

  it("does nothing with Shift held, which would type a capital Q into the field", async () => {
    enter("comment", ["view", "play", "comment"]);
    await press(document.body, { key: "Q", shiftKey: true });
    expect(focused).not.toHaveBeenCalled();
  });

  it("does nothing with Ctrl held or with focus already in a field", async () => {
    enter("comment", ["view", "play", "comment"]);
    await press(document.body, { key: "q", ctrlKey: true });
    const field = document.createElement("textarea");
    document.body.append(field);
    await press(field, { key: "q" });
    field.remove();
    expect(focused).not.toHaveBeenCalled();
  });
});

it("binds the Action bar's keys: S, X, I, ., B, C, Shift+C and Shift+S", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  const keys: [KeyboardEventInit & { key: string }, string][] = [
    [{ key: "s", code: "KeyS" }, "edit.split"],
    [{ key: "S", code: "KeyS", shiftKey: true }, "track.soloToggle"],
    [{ key: "x", code: "KeyX" }, "edit.keep"],
    [{ key: "i", code: "KeyI" }, "edit.inspect"],
    [{ key: ".", code: "Period" }, "edit.more"],
    [{ key: "b", code: "KeyB" }, "edit.hearAfter"],
    [{ key: "c", code: "KeyC" }, "comment.draftAt"],
    [{ key: "C", code: "KeyC", shiftKey: true }, "edit.addChapter"],
  ];
  for (const [init, id] of keys)
    expect(await press(canvas, init), `${init.key}`).toEqual([id]);
});

it("Shift+Space hears on a focused button instead of clicking it", async () => {
  render(<KeymapHost />);
  const button = screen.getByRole("button", { name: "Boundary button" });
  const click = vi.fn();
  button.addEventListener("click", click);
  button.focus();
  expect(
    await press(button, { key: " ", code: "Space", shiftKey: true }),
  ).toEqual(["edit.hear"]);
  // The browser would click on the keyup: the listener takes it.
  const up = new KeyboardEvent("keyup", {
    key: " ",
    code: "Space",
    shiftKey: true,
    bubbles: true,
    cancelable: true,
  });
  button.dispatchEvent(up);
  expect(up.defaultPrevented).toBe(true);
  expect(click).not.toHaveBeenCalled();
});

it("leaves a plain Space keyup alone and never takes a Space it did not handle", () => {
  render(<KeymapHost />);
  const up = new KeyboardEvent("keyup", {
    key: " ",
    bubbles: true,
    cancelable: true,
  });
  screen.getByRole("button", { name: "Boundary button" }).dispatchEvent(up);
  expect(up.defaultPrevented).toBe(false);
});

function keyEvent(
  target: Element,
  type: "keydown" | "keyup",
  init: KeyboardEventInit & { key: string },
) {
  const event = new KeyboardEvent(type, {
    bubbles: true,
    cancelable: true,
    code: init.key === " " ? "Space" : init.key,
    ...init,
  });
  target.dispatchEvent(event);
  return event;
}

async function settle() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

function markedWord() {
  const button = screen.getByRole("button", { name: "Script word" });
  const click = vi.fn();
  button.addEventListener("click", click);
  button.focus();
  return { button, click };
}

function recordKeys() {
  const log: [string, boolean][] = [];
  const record = (e: KeyboardEvent) => {
    if (e.key === " ") log.push([e.type, e.defaultPrevented]);
  };
  window.addEventListener("keydown", record);
  window.addEventListener("keyup", record);
  return {
    log,
    stop: () => {
      window.removeEventListener("keydown", record);
      window.removeEventListener("keyup", record);
    },
  };
}

const executed = () => vi.mocked(execute).mock.calls.map(([id]) => id);

describe("Space on a [data-space-plays] object", () => {
  afterEach(() => {
    _resetKeymapOverridesForTests();
  });

  beforeEach(() => {
    vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  });

  it("plays on Space from a focused marked object and never clicks it", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { button, click } = markedWord();
    const prevented: boolean[] = [];
    const record = (e: KeyboardEvent) => prevented.push(e.defaultPrevented);
    window.addEventListener("keydown", record);
    window.addEventListener("keyup", record);
    await user.keyboard(" ");
    window.removeEventListener("keydown", record);
    window.removeEventListener("keyup", record);
    expect(button).toHaveFocus();
    await waitFor(() =>
      expect(vi.mocked(execute)).toHaveBeenCalledWith(
        "transport.togglePlay",
        expect.anything(),
        expect.objectContaining({ skipWhen: true }),
      ),
    );
    expect(executed()).toEqual(["transport.togglePlay"]);
    expect(click).not.toHaveBeenCalled();
    expect(prevented).toEqual([true, true]);
  });

  it("keeps Enter as a marked object's activation", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { click } = markedWord();
    await user.keyboard("{Enter}");
    await settle();
    expect(click).toHaveBeenCalledTimes(1);
    expect(executed()).toEqual([]);
  });

  it("does not click a marked object when Play is refused", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    useDawStore.setState({ stage: "review", timelineFocused: false });
    const { click } = markedWord();
    const keys = recordKeys();
    await user.keyboard(" ");
    keys.stop();
    await settle();
    expect(executed()).not.toContain("transport.togglePlay");
    expect(click).not.toHaveBeenCalled();
    expect(keys.log).toEqual([
      ["keydown", true],
      ["keyup", true],
    ]);
  });

  it("takes a marked object's Space keyup while a menu holds the keys", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { click } = markedWord();
    vi.mocked(keymapHandoff).mockReturnValueOnce([]);
    const keys = recordKeys();
    await user.keyboard(" ");
    keys.stop();
    await settle();
    expect(keys.log).toEqual([
      ["keydown", false],
      ["keyup", true],
    ]);
    expect(click).not.toHaveBeenCalled();
    expect(executed()).toEqual([]);
  });

  it("a marked Space inside a modal that hands on other keys neither plays nor clicks", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { click } = markedWord();
    vi.mocked(keymapHandoff).mockReturnValueOnce(["history.undo"]);
    const keys = recordKeys();
    await user.keyboard(" ");
    keys.stop();
    await settle();
    expect(executed()).toEqual([]);
    expect(click).not.toHaveBeenCalled();
    expect(keys.log).toEqual([
      ["keydown", true],
      ["keyup", true],
    ]);
  });

  it("a held Space on a marked object toggles once and never clicks", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { click } = markedWord();
    const keys = recordKeys();
    await user.keyboard("[Space>3/]");
    keys.stop();
    await settle();
    expect(executed()).toEqual(["transport.togglePlay"]);
    expect(keys.log.length).toBeGreaterThan(1);
    expect(keys.log.every(([, prevented]) => prevented)).toBe(true);
    expect(click).not.toHaveBeenCalled();
  });

  it("Shift+Space on a marked object hears; releasing Shift first neither clicks nor toggles", async () => {
    render(<KeymapHost />);
    const { button } = markedWord();
    keyEvent(button, "keydown", { key: " ", shiftKey: true });
    keyEvent(button, "keyup", { key: "Shift" });
    const repeat = keyEvent(button, "keydown", { key: " ", repeat: true });
    const up = keyEvent(button, "keyup", { key: " " });
    await settle();
    expect(executed()).toEqual(["edit.hear"]);
    expect(repeat.defaultPrevented).toBe(true);
    expect(up.defaultPrevented).toBe(true);
  });

  it("Shift+Space on a marked object hears through a real key sequence and never clicks", async () => {
    const user = userEvent.setup();
    render(<KeymapHost />);
    const { click } = markedWord();
    const keys = recordKeys();
    await user.keyboard("{Shift>}[Space>]{/Shift}[/Space]");
    keys.stop();
    await settle();
    expect(executed()).toEqual(["edit.hear"]);
    expect(keys.log.filter(([type]) => type === "keyup").at(-1)).toEqual([
      "keyup",
      true,
    ]);
    expect(click).not.toHaveBeenCalled();
  });

  it("leaves a marked object's Space native once Play is remapped off Space", async () => {
    const user = userEvent.setup();
    setKeymapOverride("transport.togglePlay", ["P"]);
    render(<KeymapHost />);
    const { click } = markedWord();
    const keys = recordKeys();
    await user.keyboard(" ");
    keys.stop();
    await settle();
    expect(click).toHaveBeenCalledTimes(1);
    expect(executed()).toEqual([]);
    expect(keys.log).toEqual([
      ["keydown", false],
      ["keyup", false],
    ]);
  });

  it("leaves a marked object's Shift+Space native once Hear is remapped", async () => {
    const user = userEvent.setup();
    setKeymapOverride("edit.hear", ["H"]);
    render(<KeymapHost />);
    markedWord();
    const keys = recordKeys();
    await user.keyboard("{Shift>}[Space]{/Shift}");
    keys.stop();
    await settle();
    expect(executed()).not.toContain("edit.hear");
    expect(executed()).not.toContain("transport.togglePlay");
    expect(keys.log.filter(([type]) => type === "keyup")).toEqual([
      ["keyup", false],
    ]);
  });

  it("says the Record no-player line for a marked object like the body does", async () => {
    const user = userEvent.setup();
    vi.mocked(execute).mockImplementation(async () => ({
      status: "disabled",
      reason: RECORD_NO_PLAYER_REASON,
    }));
    render(<KeymapHost />);
    useDawStore.setState({
      stage: "record",
      timelineFocused: true,
      statusAnnouncement: "",
    });
    const { click } = markedWord();
    await user.keyboard(" ");
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        RECORD_NO_PLAYER_REASON,
      ),
    );
    expect(click).not.toHaveBeenCalled();
  });
});

describe("a Space keyup the page never saw", () => {
  beforeEach(() => {
    vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
  });

  it.each([
    ["blur", true],
    ["a new Space press", false],
  ])(
    "does not swallow a later button's Space after %s",
    async (_name, blur) => {
      render(<KeymapHost />);
      keyEvent(screen.getByTestId("canvas"), "keydown", {
        key: " ",
        shiftKey: true,
      });
      await settle();
      expect(executed()).toEqual(["edit.hear"]);
      const button = screen.getByRole("button", { name: "Boundary button" });
      if (blur) {
        act(() => {
          window.dispatchEvent(new Event("blur"));
        });
      } else {
        keyEvent(button, "keydown", { key: " " });
      }
      const up = keyEvent(button, "keyup", { key: " " });
      expect(up.defaultPrevented).toBe(false);
    },
  );
});

it("ignores a key while an IME composition is open", async () => {
  render(<KeymapHost />);
  expect(
    await press(screen.getByTestId("canvas"), {
      key: "s",
      code: "KeyS",
      isComposing: true,
    }),
  ).toEqual([]);
  expect(
    await press(screen.getByTestId("canvas"), {
      key: "Process",
      keyCode: 229,
    }),
  ).toEqual([]);
});

it("does not repeat Split while S is held", async () => {
  render(<KeymapHost />);
  expect(
    await press(screen.getByTestId("canvas"), {
      key: "s",
      code: "KeyS",
      repeat: true,
    }),
  ).toEqual([]);
});

it("says why a refused edit did nothing, in the live region", async () => {
  render(<KeymapHost />);
  useDawStore.setState({ statusAnnouncement: "" });
  vi.mocked(execute).mockImplementation(async () => ({
    status: "disabled",
    reason: "Move the playhead onto the clip to split it",
  }));
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), {
      key: "s",
      code: "KeyS",
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(useDawStore.getState().statusAnnouncement).toBe(
    "Move the playhead onto the clip to split it",
  );
});

async function pressSplitRefused(result: { told?: true }) {
  render(<KeymapHost />);
  useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  vi.mocked(execute).mockImplementation(async () => {
    useDawStore.getState().announceStatus("Own message", { tone: "error" });
    return {
      status: "disabled",
      reason: "Generic reason",
      ...result,
    };
  });
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), {
      key: "s",
      code: "KeyS",
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

it("leaves a handler's own message standing when its disabled result is told", async () => {
  await pressSplitRefused({ told: true });
  expect(useDawStore.getState().statusAnnouncement).toBe("Own message");
});

it("announces the reason at error tone when a disabled result was not told", async () => {
  await pressSplitRefused({});
  const s = useDawStore.getState();
  expect(s.statusAnnouncement).toBe("Generic reason");
  expect(s.feedbackToast?.tone).toBe("error");
});

async function pressRealKey(key: string, code: string) {
  vi.mocked(execute).mockImplementation(actualExecute);
  useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), { key, code });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

it("says B has nothing to hear in the status tone, not as an error", async () => {
  render(<KeymapHost />);
  useDawStore.setState({ stage: "edit", selection: null });
  await pressRealKey("b", "KeyB");
  const s = useDawStore.getState();
  expect(s.statusAnnouncement).toBe("Select a suggestion to hear it applied.");
  expect(s.feedbackToast?.message).toBe(s.statusAnnouncement);
  expect(s.feedbackToast?.tone).toBe("status");
});

it("keeps the error tone for another command that announces its refusal", async () => {
  render(<KeymapHost />);
  useDawStore.setState({ stage: "edit", selection: null });
  vi.mocked(execute).mockImplementation(async () => ({
    status: "disabled",
    reason: "Nothing to inspect",
  }));
  useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  await act(async () => {
    fireEvent.keyDown(screen.getByTestId("canvas"), { key: "i", code: "KeyI" });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  const s = useDawStore.getState();
  expect(s.statusAnnouncement).toBe("Nothing to inspect");
  expect(s.feedbackToast?.tone).toBe("error");
});

it("keeps the error tone when B's preview fails", async () => {
  render(<KeymapHost />);
  useDawStore.setState({
    stage: "edit",
    project: {
      ...minimalProject(),
      pending_edits: [pendingEditView({ id: "pending-1" })],
    },
    selection: { kind: "pending", id: "pending-1", trackId: "mira-voice" },
    statusAnnouncement: "",
    feedbackToast: null,
  });
  vi.mocked(playPendingPreview).mockResolvedValueOnce({
    status: "disabled",
    reason: "This share cannot play audio",
  } as never);
  await pressRealKey("b", "KeyB");
  const s = useDawStore.getState();
  expect(s.statusAnnouncement).toBe("This share cannot play audio");
  expect(s.feedbackToast?.tone).toBe("error");
});

it("plays the suggestion and says nothing when B has one selected", async () => {
  render(<KeymapHost />);
  useDawStore.setState({
    stage: "edit",
    project: {
      ...minimalProject(),
      pending_edits: [pendingEditView({ id: "pending-1" })],
    },
    selection: { kind: "pending", id: "pending-1", trackId: "mira-voice" },
  });
  await pressRealKey("b", "KeyB");
  const s = useDawStore.getState();
  expect(playPendingPreview).toHaveBeenCalledWith(
    "/tmp/keymap-project",
    "pending-1",
    "suggested",
  );
  expect(s.statusAnnouncement).toBe("");
  expect(s.feedbackToast).toBeNull();
});

it.each([
  ["L", { key: "l", code: "KeyL" }],
  ["K", { key: "k", code: "KeyK" }],
])(
  "says %s has no player on Record in the status line without a toast",
  async (_name, init) => {
    useDawStore.setState({ stage: "record", feedbackToast: null });
    render(<KeymapHost />);
    await act(async () => {
      fireEvent.keyDown(screen.getByTestId("canvas"), init);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    const s = useDawStore.getState();
    expect(s.statusAnnouncement).toBe("Record has no player.");
    expect(s.feedbackToast).toBeNull();
    expect(s.isPlaying).toBe(false);
  },
);

it("leaves Split, Undo, Backspace and the playhead keys to a focused Scrub field, but not Escape", async () => {
  render(
    <>
      <KeymapHost />
      <span role="spinbutton" tabIndex={0} aria-label="Fade in" />
    </>,
  );
  const field = screen.getByRole("spinbutton", { name: "Fade in" });
  const press = async (init: KeyboardEventInit) => {
    await act(async () => {
      fireEvent.keyDown(field, { bubbles: true, cancelable: true, ...init });
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  };
  await press({ key: "s", code: "KeyS" });
  await press({ key: "z", code: "KeyZ", ctrlKey: true });
  await press({ key: " ", code: "Space" });
  await press({ key: "ArrowRight", code: "ArrowRight" });
  await press({ key: "Home", code: "Home" });
  await press({ key: "Backspace", code: "Backspace" });
  await press({ key: "Delete", code: "Delete" });
  expect(execute).not.toHaveBeenCalled();
  act(() =>
    useDawStore.setState({
      selection: { kind: "clip", id: "c1", trackId: "host" },
    }),
  );
  await press({ key: "Escape", code: "Escape" });
  expect(execute).toHaveBeenCalledWith(
    "edit.clearSelection",
    expect.anything(),
    expect.anything(),
  );
});

it("leaves J, L and Z to a text field or contenteditable", async () => {
  render(
    <>
      <KeymapHost />
      <input aria-label="Note" />
      <div contentEditable suppressContentEditableWarning data-testid="rich" />
    </>,
  );
  Object.defineProperty(screen.getByTestId("rich"), "isContentEditable", {
    value: true,
  });
  const targets = [
    screen.getByRole("textbox", { name: "Note" }),
    screen.getByTestId("rich"),
  ];
  for (const target of targets) {
    for (const [key, code] of [
      ["j", "KeyJ"],
      ["l", "KeyL"],
      ["z", "KeyZ"],
    ]) {
      vi.mocked(execute).mockClear();
      await act(async () => {
        fireEvent.keyDown(target, {
          key,
          code,
          bubbles: true,
          cancelable: true,
        });
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      expect(execute).not.toHaveBeenCalled();
    }
  }
});

describe("the Player's Go to time field", () => {
  const open = async () => {
    render(
      <>
        <KeymapHost />
        <Player
          form="bar"
          playing={false}
          time="12:04"
          total="52:10"
          duration={3130}
          onPlayPause={() => undefined}
          onSeekTo={() => undefined}
        />
      </>,
    );
    await userEvent.click(screen.getByRole("button", { name: /Go to time/ }));
    vi.mocked(execute).mockClear();
    vi.mocked(execute).mockImplementation(async () => ({ status: "ok" }));
    return screen.getByRole("textbox", { name: "Go to time" });
  };

  it("runs no transport or edit command for the keys typed in it", async () => {
    useDawStore.setState({ stage: "edit" });
    const input = await open();
    expect(await pressOnCanvas("j", "KeyJ")).not.toEqual([]);
    vi.mocked(execute).mockClear();
    await userEvent.keyboard(
      "jkl bB{ArrowLeft}{ArrowRight}{ArrowUp}{ArrowDown}",
    );
    await userEvent.keyboard("{Backspace}{Delete}");
    await userEvent.keyboard("{Control>}z{/Control}{Meta>}z{/Meta}");
    await userEvent.keyboard("{Control>}{Shift>}z{/Shift}{/Control}");
    expect(input).toBeInTheDocument();
    expect(vi.mocked(execute)).not.toHaveBeenCalled();
  });

  it("keeps Escape inside the field instead of letting it reach the window", async () => {
    useDawStore.setState({ followingClientId: "peer", stage: "edit" });
    const input = await open();
    const atWindow = vi.fn();
    window.addEventListener("keydown", atWindow);
    try {
      fireEvent.keyDown(screen.getByTestId("canvas"), { key: "Escape" });
      expect(atWindow).toHaveBeenCalledTimes(1);
      atWindow.mockClear();
      fireEvent.keyDown(input, { key: "Escape" });
      expect(atWindow).not.toHaveBeenCalled();
    } finally {
      window.removeEventListener("keydown", atWindow);
    }
    expect(useDawStore.getState().followingClientId).toBe("peer");
    expect(screen.queryByRole("textbox", { name: "Go to time" })).toBeNull();
  });
});

function rangedProject() {
  return minimalProject({
    render_status: {
      needs_rerender: false,
      reconciliation: { stale: false },
      premix: { exists: true },
    },
    tracks: [sampleTrack({ id: "a", range_media_seal: "a" })],
    clips: {
      tracks: {
        a: [
          clipRow({
            id: "c",
            track_id: "a",
            source_id: null,
            source_start: 0,
            source_end: 5,
            timeline_start: 10,
            timeline_end: 15,
          }),
        ],
      },
      clip_count: 1,
    },
  });
}

async function pressModE(target: Element) {
  await act(async () => {
    fireEvent.keyDown(target, {
      key: "e",
      code: "KeyE",
      ctrlKey: true,
      bubbles: true,
      cancelable: true,
    });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

it("Mod+E with one range selected exports it in place and does not request the export", async () => {
  const project = rangedProject();
  const target = makeRangeTarget(project, [{ start: 11, end: 12 }], ["a"])!;
  useDawStore.setState({
    project,
    selection: { kind: "range", target },
    stage: "edit",
  });
  vi.mocked(startBounce).mockClear();
  setChrome({ exportRequested: false });
  render(<KeymapHost />);
  await pressModE(screen.getByRole("button", { name: "Boundary button" }));
  const s = useDawStore.getState();
  expect(execute).toHaveBeenCalledWith(
    "export.deliverables",
    expect.anything(),
    expect.anything(),
  );
  expect(s.stage).toBe("edit");
  expect(startBounce).toHaveBeenCalledWith({
    range: target,
    trackIds: ["a"],
    source: "mix",
    formats: ["wav"],
  });
  expect(s.chrome.exportRequested).toBe(false);
});

it("Mod+E with no range selected asks for the full export once", async () => {
  useDawStore.setState({ selection: null });
  vi.mocked(startBounce).mockClear();
  setChrome({ exportRequested: false });
  render(<KeymapHost />);
  await pressModE(screen.getByRole("button", { name: "Boundary button" }));
  const s = useDawStore.getState();
  expect(s.stage).toBe("deliver");
  expect(s.chrome.exportRequested).toBe(true);
  expect(startBounce).not.toHaveBeenCalled();
});

it("Mod+E from a Deliver text field is left to the field", async () => {
  useDawStore.setState({ selection: null, stage: "deliver" });
  setChrome({ exportRequested: false });
  render(
    <>
      <KeymapHost />
      <input aria-label="Chapter title" />
    </>,
  );
  await pressModE(screen.getByRole("textbox", { name: "Chapter title" }));
  expect(useDawStore.getState().chrome.exportRequested).toBe(false);
});

it("starts a take on R, stops it only on a 600 ms hold, and pauses on P", async () => {
  const calls: string[] = [];
  setRoomKeys({
    take: "idle",
    start: () => calls.push("start"),
    stop: () => calls.push("stop"),
    pause: () => calls.push("pause"),
  });
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  await act(async () => {
    fireEvent.keyDown(canvas, { key: "r", code: "KeyR" });
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(calls).toEqual(["start"]);

  vi.useFakeTimers();
  setRoomKeys({
    take: "live",
    start: () => calls.push("start"),
    stop: () => calls.push("stop"),
    pause: () => calls.push("pause"),
  });
  fireEvent.keyDown(canvas, { key: "r", code: "KeyR" });
  await vi.advanceTimersByTimeAsync(300);
  fireEvent.keyUp(canvas, { key: "r", code: "KeyR" });
  await vi.advanceTimersByTimeAsync(600);
  expect(calls).toEqual(["start"]);
  fireEvent.keyDown(canvas, { key: "r", code: "KeyR" });
  await vi.advanceTimersByTimeAsync(650);
  expect(calls).toEqual(["start", "stop"]);
  fireEvent.keyUp(canvas, { key: "r", code: "KeyR" });
  fireEvent.keyDown(canvas, { key: "p", code: "KeyP" });
  await vi.advanceTimersByTimeAsync(10);
  vi.useRealTimers();
  expect(calls).toEqual(["start", "stop", "pause"]);
  setRoomKeys(null);
});

it("keeps the R hold through other keyups and drops it when the take ends mid-hold", async () => {
  const calls: string[] = [];
  const handlers = (take: "idle" | "live") => ({
    take,
    stop: () => calls.push("stop"),
  });
  setRoomKeys(handlers("live"));
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  vi.useFakeTimers();
  fireEvent.keyDown(canvas, { key: "r", code: "KeyR" });
  await vi.advanceTimersByTimeAsync(300);
  fireEvent.keyUp(canvas, { key: "Shift", code: "ShiftLeft" });
  await vi.advanceTimersByTimeAsync(400);
  expect(calls).toEqual(["stop"]);
  fireEvent.keyUp(canvas, { key: "r", code: "KeyR" });
  fireEvent.keyDown(canvas, { key: "r", code: "KeyR" });
  await vi.advanceTimersByTimeAsync(300);
  setRoomKeys(handlers("idle"));
  await vi.advanceTimersByTimeAsync(400);
  vi.useRealTimers();
  expect(calls).toEqual(["stop"]);
  setRoomKeys(null);
});

const pendingSelection = {
  kind: "pending" as const,
  id: "cut_1",
  trackId: "host",
};

function keyUp(target: Element, init: KeyboardEventInit & { key: string }) {
  return act(async () => {
    fireEvent.keyUp(target, init);
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

const A = { key: "a", code: "KeyA" };

function runs(): unknown[][] {
  return vi
    .mocked(execute)
    .mock.calls.filter(([id]) => id === "transport.hearOriginal")
    .map(([, args]) => [args]);
}

it("A with a suggestion selected hears it and never touches the original", async () => {
  useDawStore.setState({ selection: pendingSelection });
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  expect(await press(canvas, A)).toEqual(["edit.hearBefore"]);
  await keyUp(canvas, A);
  expect(runs()).toEqual([]);
});

it("holds A with nothing selected to hear the original and lets go to restore", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  expect(await press(canvas, A)).toEqual(["transport.hearOriginal"]);
  expect(runs()).toEqual([[{ on: true }]]);
  await keyUp(canvas, A);
  expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);
  await keyUp(canvas, A);
  expect(runs()).toHaveLength(2);
});

it.each([
  ["clip", { kind: "clip", id: "c1", trackId: "host" }],
  [
    "word",
    {
      kind: "transcriptRange",
      trackId: "host",
      startWordIndex: 1,
      endWordIndex: 2,
    },
  ],
  ["seam", { kind: "applied", id: "edit-1", trackId: "host" }],
  ["track", { kind: "track", trackId: "host" }],
] as const)(
  "holds A with a %s selected to hear the original",
  async (_name, selection) => {
    useDawStore.setState({ selection: selection as never });
    render(<KeymapHost />);
    const canvas = screen.getByTestId("canvas");
    expect(await press(canvas, A)).toEqual(["transport.hearOriginal"]);
    expect(runs()).toEqual([[{ on: true }]]);
    await keyUp(canvas, A);
    expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);
  },
);

it("releases A on the physical key even when Option changes the key to a symbol", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  await press(canvas, A);
  await keyUp(canvas, { key: "å", code: "KeyA" });
  expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);
});

it("drops key repeats while A is held", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  await press(canvas, A);
  await press(canvas, { ...A, repeat: true });
  expect(runs()).toEqual([]);
});

it("restores when the window blurs or the tab hides", async () => {
  render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  await press(canvas, A);
  await act(async () => {
    window.dispatchEvent(new Event("blur"));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);

  await press(canvas, A);
  vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);
  vi.restoreAllMocks();
});

it("restores when the selection changes or a dialog opens mid-hold", async () => {
  const { rerender } = render(<KeymapHost />);
  const canvas = screen.getByTestId("canvas");
  await press(canvas, A);
  useDawStore.setState({ selection: pendingSelection });
  await keyUp(canvas, A);
  expect(runs()).toEqual([[{ on: true }], [{ on: false }]]);

  useDawStore.setState({ selection: null });
  await press(canvas, A);
  rerender(
    <>
      <KeymapHost />
      <Dialog open title="Remove track?" onClose={() => undefined}>
        <p>Remove it?</p>
      </Dialog>
    </>,
  );
  await waitFor(() =>
    expect(runs()).toEqual([[{ on: true }], [{ on: false }]]),
  );
});

it("restores when the listener unmounts mid-hold", async () => {
  const { unmount } = render(<KeymapHost />);
  await press(screen.getByTestId("canvas"), A);
  unmount();
  await waitFor(() =>
    expect(runs()).toEqual([[{ on: true }], [{ on: false }]]),
  );
});

describe("Commands and shortcuts (/ and ?)", () => {
  it("opens on bare / and ?, and ignores Mod+/ and Alt+/", async () => {
    render(<KeymapHost />);
    const canvas = screen.getByTestId("canvas");
    expect(await press(canvas, { key: "/", code: "Slash" })).toEqual([
      "ui.toggleCommandPalette",
    ]);
    expect(
      await press(canvas, { key: "?", code: "Slash", shiftKey: true }),
    ).toEqual(["ui.toggleCommandPalette"]);
    expect(
      await press(canvas, { key: "/", code: "Period", shiftKey: true }),
    ).toEqual(["ui.toggleCommandPalette"]);

    for (const mods of [
      { metaKey: true },
      { ctrlKey: true },
      { altKey: true },
    ]) {
      expect(await press(canvas, { key: "/", code: "Slash", ...mods })).toEqual(
        [],
      );
    }
  });

  it("leaves / to <input>, <textarea>, contentEditable, and an open palette dialog", async () => {
    const { rerender } = render(
      <>
        <KeymapHost />
        <input aria-label="Search commands" />
        <textarea aria-label="Notes" />
        <div
          contentEditable
          suppressContentEditableWarning
          data-testid="rich"
        />
      </>,
    );
    Object.defineProperty(screen.getByTestId("rich"), "isContentEditable", {
      value: true,
    });
    for (const target of [
      screen.getByRole("textbox", { name: "Search commands" }),
      screen.getByRole("textbox", { name: "Notes" }),
      screen.getByTestId("rich"),
    ]) {
      expect(await press(target, { key: "/", code: "Slash" })).toEqual([]);
    }

    rerender(
      <>
        <KeymapHost />
        <Dialog open title="Commands and shortcuts" onClose={() => undefined}>
          <input aria-label="Search commands" />
        </Dialog>
      </>,
    );
    const search = await screen.findByRole("textbox", {
      name: "Search commands",
    });
    expect(await press(search, { key: "/", code: "Slash" })).toEqual([]);
    expect(
      await press(screen.getByRole("button", { name: "Close" }), {
        key: "/",
        code: "Slash",
      }),
    ).toEqual([]);
  });
});

describe("stage.handoff (Mod+Enter)", () => {
  it("stays quiet outside Prepare and announces Prepare hand-off refusals", async () => {
    render(<KeymapHost />);
    const canvas = screen.getByTestId("canvas");
    const modEnter = { key: "Enter", code: "Enter", ctrlKey: true };
    useDawStore.setState({ stage: "edit" });
    useDawStore.getState().announceStatus("");

    expect(fireEvent.keyDown(canvas, modEnter)).toBe(true);
    expect(useDawStore.getState().statusAnnouncement).toBe("");
    expect(vi.mocked(execute)).not.toHaveBeenCalledWith(
      "stage.handoff",
      expect.anything(),
      expect.anything(),
    );

    const run = vi.fn();
    useDawStore.setState({ stage: "prepare" });
    disposeHandle = offerStageHandoff({
      run,
      disabledReason: "Still getting ready",
    });

    expect(fireEvent.keyDown(canvas, modEnter)).toBe(false);
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Still getting ready",
      ),
    );
    expect(run).not.toHaveBeenCalled();
  });
});

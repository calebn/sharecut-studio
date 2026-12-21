import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useProgramSession } from "../hooks/useProgramSession";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramView } from "../types/project.generated";
import { sendProgramCommand } from "../video/programCommands";
import { useDawKeymapListener } from "./listener";

vi.mock("../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));

const PATH = "/episodes/ep-listener/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const VIDEO = programView({
  cameras: [
    programCamera("cam-1", { label: "Host", wide: true }),
    programCamera("cam-2", { label: "Guest" }),
  ],
  shots: [
    programShot("shot-1", 0, 5, "cam-1"),
    programShot("shot-2", 5, 10, "cam-2"),
  ],
});

function Host() {
  useDawKeymapListener();
  useProgramSession(PATH);
  return (
    <>
      <input aria-label="Notes" />
      <div data-testid="canvas">Timeline</div>
    </>
  );
}

function setup(
  video: ProgramView | null,
  patch: Partial<ReturnType<typeof useDawStore.getState>> = {},
) {
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      timeline_duration_sec: 40,
      tracks: [sampleTrack({ id: "host" })],
      video,
    }),
  );
  useDawStore.setState({
    guestMode: null,
    selection: null,
    stage: "edit",
    shellBreakpoint: "desktop",
    playheadSec: 4,
    isPlaying: false,
    ...patch,
  });
  return render(<Host />);
}

function press(target: Element, init: KeyboardEventInit) {
  act(() => {
    fireEvent.keyDown(target, init);
  });
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  sent.mockReset();
  sent.mockResolvedValue({
    changed: true,
    switchCount: 1,
    summary: "",
    stillLocked: [],
    queued: false,
    shotId: null,
    historyHead: null,
  });
});

afterEach(() => {
  clearRegisteredCommands();
});

describe("Program keys through the keymap listener", () => {
  it("switches the angle on a digit while editing a video project", async () => {
    setup(VIDEO);
    press(screen.getByTestId("canvas"), { key: "2", code: "Digit2" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls[0]?.[1]).toEqual({
      kind: "pin",
      payload: { cam: "cam-2", start: 4 },
    });
  });

  it("reads the digit row by position on AZERTY and the numpad", async () => {
    setup(VIDEO);
    press(screen.getByTestId("canvas"), { key: "é", code: "Digit2" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    press(screen.getByTestId("canvas"), { key: "1", code: "Numpad1" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(2));
    expect(sent.mock.calls[1]?.[1]).toEqual({
      kind: "pin",
      payload: { cam: "cam-1", start: 4 },
    });
  });

  it("does nothing on an audio-only project", () => {
    setup(null);
    press(screen.getByTestId("canvas"), { key: "2", code: "Digit2" });
    press(screen.getByTestId("canvas"), { key: "w", code: "KeyW" });
    expect(sent).not.toHaveBeenCalled();
  });

  it("does nothing while typing in a field", () => {
    setup(VIDEO);
    press(screen.getByLabelText("Notes"), { key: "2", code: "Digit2" });
    expect(sent).not.toHaveBeenCalled();
  });

  it("does nothing on the phone layout", () => {
    setup(VIDEO, { shellBreakpoint: "phone" });
    press(screen.getByTestId("canvas"), { key: "2", code: "Digit2" });
    expect(sent).not.toHaveBeenCalled();
  });

  it("does nothing on the Review stage with the studio closed", () => {
    setup(VIDEO, { stage: "review" });
    press(screen.getByTestId("canvas"), { key: "2", code: "Digit2" });
    expect(sent).not.toHaveBeenCalled();
  });

  it("works on any stage while the Video studio is open", async () => {
    setup(VIDEO, { stage: "record" });
    act(() => {
      useDawStore.setState((s) =>
        s.programSession
          ? { programSession: { ...s.programSession, studioOpen: true } }
          : s,
      );
    });
    press(screen.getByTestId("canvas"), { key: "2", code: "Digit2" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
  });

  it("ignores a key-repeat of a digit", () => {
    setup(VIDEO);
    press(screen.getByTestId("canvas"), {
      key: "2",
      code: "Digit2",
      repeat: true,
    });
    expect(sent).not.toHaveBeenCalled();
  });

  it("previews a camera while Alt is held and drops it when the digit is released", async () => {
    setup(VIDEO);
    press(screen.getByTestId("canvas"), {
      key: "2",
      code: "Digit2",
      altKey: true,
    });
    await vi.waitFor(() =>
      expect(
        useDawStore.getState().programSession?.previewIndex,
      ).not.toBeNull(),
    );
    expect(sent).not.toHaveBeenCalled();
    act(() => {
      fireEvent.keyUp(screen.getByTestId("canvas"), {
        key: "2",
        code: "Digit2",
      });
    });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.previewIndex).toBeNull(),
    );
  });
});

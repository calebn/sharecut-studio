import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useProgramSession } from "../hooks/useProgramSession";
import { ProgramBar } from "../stage/edit/ProgramBar";
import { useDawStore } from "../state/dawStore";
import { Sheet } from "../system/Sheet";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import type { ProgramView } from "../types/project.generated";
import { registerInlineConfirm } from "../utils/inlineConfirmGate";
import { sendProgramCommand } from "../video/programCommands";
import { useDawKeymapListener } from "./listener";
import { VIDEO_SHEET_SHORTCUTS } from "./registryVideo";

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

function Keymap() {
  useDawKeymapListener();
  useProgramSession(PATH);
  return null;
}

function Host({ onClose }: { readonly onClose?: () => void }) {
  return (
    <>
      <Keymap />
      {onClose ? (
        <Sheet
          form="centered"
          open
          title="Video studio"
          onClose={onClose}
          shortcuts={VIDEO_SHEET_SHORTCUTS}
        >
          <button type="button">Tile</button>
        </Sheet>
      ) : null}
      <input aria-label="Notes" />
      <div data-testid="canvas">Timeline</div>
    </>
  );
}

function setup(
  video: ProgramView | null,
  patch: Partial<ReturnType<typeof useDawStore.getState>> = {},
  onClose?: () => void,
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
  return render(<Host onClose={onClose} />);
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

  it("zooms out on an AZERTY minus and sends no Program command", async () => {
    setup(VIDEO);
    const before = useDawStore.getState().zoomPxPerSec;
    press(screen.getByTestId("canvas"), { key: "-", code: "Digit6" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().zoomPxPerSec).not.toBe(before),
    );
    expect(sent).not.toHaveBeenCalled();
  });

  it("leaves a number pad with NumLock off to End and sends no camera", () => {
    setup(VIDEO);
    press(screen.getByTestId("canvas"), { key: "End", code: "Numpad1" });
    expect(sent).not.toHaveBeenCalled();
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

  it("keeps the preview when the fingers roll from one digit to the next", async () => {
    setup(VIDEO);
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
    const canvas = screen.getByTestId("canvas");
    const preview = () => useDawStore.getState().programSession?.previewIndex;
    const lift = (digit: string) =>
      act(() => {
        fireEvent.keyUp(canvas, { key: digit, code: `Digit${digit}` });
      });
    press(canvas, { key: "1", code: "Digit1", altKey: true });
    await vi.waitFor(() => expect(preview()).toBe(0));
    press(canvas, { key: "2", code: "Digit2", altKey: true });
    await vi.waitFor(() => expect(preview()).toBe(1));
    lift("1");
    expect(preview()).toBe(1);
    lift("2");
    await vi.waitFor(() => expect(preview()).toBeNull());
  });

  it("previews a camera while Alt is held and drops it when the digit is released", async () => {
    setup(VIDEO);
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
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

describe("a shot selection lives only while something shows it", () => {
  const AUTO = programView({
    mode: "auto",
    cameras: VIDEO.cameras,
    shots: VIDEO.shots,
  });
  const reviewing = (id: string) =>
    act(() => {
      useDawStore.getState().patchProgramSession({ reviewShotId: id });
      useDawStore.getState().setSelection({ kind: "shot", id }, null);
    });

  it("goes back to live switching after one Escape from review", async () => {
    setup(AUTO);
    const canvas = screen.getByTestId("canvas");
    reviewing("shot-1");
    press(canvas, { key: "Escape", code: "Escape" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.reviewShotId).toBeNull(),
    );
    expect(useDawStore.getState().selection).toBeNull();
    act(() => useDawStore.setState({ isPlaying: true, playheadSec: 6 }));
    press(canvas, { key: "2", code: "Digit2" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.livePin).not.toBeNull(),
    );
    expect(sent).not.toHaveBeenCalled();
  });

  it("goes back to live switching after the studio closes on a selected shot", async () => {
    setup(AUTO, { stage: "record" }, vi.fn());
    const canvas = screen.getByTestId("canvas");
    act(() => {
      useDawStore.getState().patchProgramSession({ studioOpen: true });
      useDawStore.getState().setSelection({ kind: "shot", id: "shot-2" }, null);
    });
    expect(useDawStore.getState().selection).not.toBeNull();
    act(() =>
      useDawStore.getState().patchProgramSession({ studioOpen: false }),
    );
    expect(useDawStore.getState().selection).toBeNull();
    act(() =>
      useDawStore.setState({ stage: "edit", isPlaying: true, playheadSec: 6 }),
    );
    press(canvas, { key: "2", code: "Digit2" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.livePin).not.toBeNull(),
    );
    expect(sent).not.toHaveBeenCalled();
  });

  it("keeps a shot the Inspector is open on after review ends, and the keys re-angle it", async () => {
    setup(AUTO);
    const canvas = screen.getByTestId("canvas");
    reviewing("shot-1");
    act(() => useDawStore.setState({ inspectorKey: "shot:shot-1" }));
    press(canvas, { key: "Escape", code: "Escape" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.reviewShotId).toBeNull(),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "shot-1",
    });
    press(canvas, { key: "2", code: "Digit2" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls[0]?.[1]).toEqual({
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-2" },
    });
  });
});

describe("every Program key follows the Program surface", () => {
  const AUTO = programView({
    mode: "auto",
    cameras: VIDEO.cameras,
    shots: VIDEO.shots,
  });
  const reviewing = (id = "shot-1") =>
    act(() => {
      useDawStore.getState().patchProgramSession({ reviewShotId: id });
      useDawStore.getState().setSelection({ kind: "shot", id }, null);
    });
  const openStudio = () =>
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));

  it("leaves Enter and the arrows to their owners on Record with the studio closed", () => {
    setup(AUTO, { stage: "record" });
    reviewing();
    const canvas = screen.getByTestId("canvas");
    const before = useDawStore.getState().playheadSec;
    press(canvas, { key: "Enter", code: "Enter" });
    press(canvas, { key: "ArrowRight", code: "ArrowRight" });
    press(canvas, { key: "ArrowLeft", code: "ArrowLeft" });
    expect(sent).not.toHaveBeenCalled();
    expect(useDawStore.getState().programSession?.reviewShotId).toBe("shot-1");
    expect(useDawStore.getState().playheadSec).toBe(before);
  });

  it("does nothing from the keys on the phone layout, and the bar's buttons still work", async () => {
    setup(AUTO, { shellBreakpoint: "phone" });
    reviewing();
    render(<ProgramBar />);
    press(screen.getByTestId("canvas"), { key: "Enter", code: "Enter" });
    expect(sent).not.toHaveBeenCalled();
    act(() => {
      fireEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.reviewShotId).toBe(
        "shot-2",
      ),
    );
  });

  it("plays and pauses on Space while Mark reviewed has focus and sends nothing", () => {
    setup(AUTO);
    reviewing();
    render(<ProgramBar />);
    const mark = screen.getByRole("button", { name: /^Mark reviewed/ });
    mark.focus();
    expect(useDawStore.getState().isPlaying).toBe(false);
    press(mark, { key: " ", code: "Space" });
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(sent).not.toHaveBeenCalled();
  });

  it("plays and pauses on Space inside the Video studio when the timeline has no focus", () => {
    setup(AUTO, { stage: "deliver", timelineFocused: false }, vi.fn());
    openStudio();
    press(screen.getByRole("dialog", { name: "Video studio" }), {
      key: " ",
      code: "Space",
    });
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it("sends one mark when Enter is pressed twice before the reply", async () => {
    sent.mockReset();
    sent.mockReturnValue(new Promise(() => undefined));
    setup(AUTO);
    reviewing();
    const canvas = screen.getByTestId("canvas");
    press(canvas, { key: "Enter", code: "Enter" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    press(canvas, { key: "Enter", code: "Enter" });
    await Promise.resolve();
    expect(sent).toHaveBeenCalledTimes(1);
  });

  it("leaves Alt+2 alone in Edit with the studio closed and previews it in the studio", async () => {
    setup(AUTO);
    const canvas = screen.getByTestId("canvas");
    let notPrevented = true;
    act(() => {
      notPrevented = fireEvent.keyDown(canvas, {
        key: "2",
        code: "Digit2",
        altKey: true,
      });
    });
    expect(notPrevented).toBe(true);
    expect(useDawStore.getState().programSession?.previewIndex).toBeNull();
    openStudio();
    press(canvas, { key: "2", code: "Digit2", altKey: true });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.previewIndex).toBe(1),
    );
  });
});

describe("held camera preview", () => {
  it("announces once while Alt+2 repeats", async () => {
    setup(VIDEO);
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
    const canvas = screen.getByTestId("canvas");
    const init = { key: "2", code: "Digit2", altKey: true };
    press(canvas, init);
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.previewIndex).toBe(1),
    );
    act(() =>
      useDawStore.getState().patchProgramSession({ previewIndex: null }),
    );
    press(canvas, { ...init, repeat: true });
    press(canvas, { ...init, repeat: true });
    await Promise.resolve();
    expect(useDawStore.getState().programSession?.previewIndex).toBeNull();
  });

  it("ends the preview when Alt is released first", async () => {
    setup(VIDEO);
    act(() => useDawStore.getState().patchProgramSession({ studioOpen: true }));
    const canvas = screen.getByTestId("canvas");
    press(canvas, { key: "2", code: "Digit2", altKey: true });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.previewIndex).toBe(1),
    );
    act(() => {
      fireEvent.keyUp(canvas, { key: "Alt", code: "AltLeft" });
    });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.previewIndex).toBeNull(),
    );
  });
});

describe("review keys and the Esc ladder", () => {
  const pin = {
    kind: "camera",
    pick: { cam: "cam-2", also: [] },
    startedAtSec: 4,
  } as const;

  it("steps with the arrows and marks with Enter only while reviewing", async () => {
    const video = programView({
      mode: "auto",
      cameras: VIDEO.cameras,
      shots: [
        programShot("a", 0, 5, "cam-1"),
        programShot("b", 5, 10, "cam-2"),
      ],
    });
    setup(video);
    const canvas = screen.getByTestId("canvas");
    press(canvas, { key: "ArrowRight", code: "ArrowRight" });
    press(canvas, { key: "Enter", code: "Enter" });
    expect(sent).not.toHaveBeenCalled();
    act(() =>
      useDawStore.getState().patchProgramSession({ reviewShotId: "a" }),
    );
    press(canvas, { key: "Enter", code: "Enter" });
    await vi.waitFor(() => expect(sent).toHaveBeenCalledTimes(1));
    expect(sent.mock.calls[0]?.[1]).toEqual({
      kind: "review",
      payload: { shot_ids: ["a"] },
    });
  });

  it("ends the live switch, then review, then closes the Video studio on successive Escapes", async () => {
    const onClose = vi.fn();
    setup(VIDEO, { stage: "record" }, onClose);
    act(() => {
      useDawStore.getState().patchProgramSession({
        studioOpen: true,
        livePin: pin,
        reviewShotId: "shot-1",
      });
      useDawStore.setState({ isPlaying: true, playheadSec: 6 });
    });
    const dialog = screen.getByRole("dialog", { name: "Video studio" });
    press(dialog, { key: "Escape", code: "Escape" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.livePin).toBeNull(),
    );
    expect(onClose).not.toHaveBeenCalled();
    press(dialog, { key: "Escape", code: "Escape" });
    await vi.waitFor(() =>
      expect(useDawStore.getState().programSession?.reviewShotId).toBeNull(),
    );
    expect(onClose).not.toHaveBeenCalled();
    press(dialog, { key: "Escape", code: "Escape" });
    await vi.waitFor(() => expect(onClose).toHaveBeenCalledTimes(1));
  });

  it("cancels an open inline confirm on Escape and keeps the live switch running", async () => {
    setup(VIDEO, { stage: "record" }, vi.fn());
    act(() => {
      useDawStore
        .getState()
        .patchProgramSession({ studioOpen: true, livePin: pin });
      useDawStore.setState({ isPlaying: true, playheadSec: 6 });
    });
    const keep = vi.fn();
    const unregister = registerInlineConfirm(keep);
    press(screen.getByRole("dialog", { name: "Video studio" }), {
      key: "Escape",
      code: "Escape",
    });
    await Promise.resolve();
    expect(useDawStore.getState().programSession?.livePin).not.toBeNull();
    unregister();
  });

  it("leaves Left and Right to a focused tab", () => {
    setup(VIDEO);
    act(() =>
      useDawStore.getState().patchProgramSession({ reviewShotId: "shot-1" }),
    );
    const tab = document.createElement("button");
    tab.setAttribute("role", "tab");
    document.body.append(tab);
    const before = useDawStore.getState().playheadSec;
    press(tab, { key: "ArrowRight", code: "ArrowRight" });
    expect(useDawStore.getState().playheadSec).toBe(before);
    tab.remove();
  });
});

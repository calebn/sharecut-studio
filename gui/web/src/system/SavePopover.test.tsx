import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { storageSentence } from "../state/storageHealth";
import { expectNoA11yViolations } from "../test/a11y";
import { SaveIndicator, type SaveIndicatorProps } from "./SaveIndicator";

const mocks = vi.hoisted(() => ({ tauri: false }));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => mocks.tauri }));

const SAVED_COPY =
  "Showing a saved copy because the host can't be reached. It is read-only.";
const COPY_NOTE =
  "A zip of the project file and its words as last saved: your edits, not the audio.";

const run = vi.fn();
const download = vi.fn(async (_signal: AbortSignal) => undefined);

beforeEach(() => {
  mocks.tauri = false;
  run.mockReset();
  download.mockReset().mockResolvedValue(undefined);
});

afterEach(() => vi.useRealTimers());

function open(props: SaveIndicatorProps) {
  const view = render(<SaveIndicator {...props} />);
  const light = screen.getAllByRole("button")[0] as HTMLElement;
  fireEvent.click(light);
  return { ...view, light, dialog: screen.getByRole("dialog") };
}

const actions = (dialog: HTMLElement) =>
  within(dialog)
    .getAllByRole("button")
    .map((button) => button.textContent?.trim());

describe("SavePopover module", () => {
  it("exports the popover", async () => {
    const mod = await import("./SavePopover");
    expect(typeof mod.SavePopover).toBe("function");
  });
});

describe("SavePopover words", () => {
  it("says Saved just now within a minute of a save, with Download a copy for the host", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(100_000);
    const { dialog } = open({
      state: "saved",
      savedAtMs: 100_000 - 59_000,
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Saved just now");
    expect(dialog).toHaveTextContent(
      "Your changes are saved in the project file.",
    );
    expect(actions(dialog)).toContain("Download a copy");
  });

  it("says All changes saved after a minute, or with no save in this tab", () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(100_000);
    const old = open({
      state: "saved",
      savedAtMs: 100_000 - 61_000,
      onDownload: download,
    });
    expect(old.dialog).toHaveAccessibleName("All changes saved");
    old.unmount();
    const none = open({ state: "saved" });
    expect(none.dialog).toHaveAccessibleName("All changes saved");
    expect(none.dialog).toHaveTextContent(
      "Your changes are saved in the project file.",
    );
    expect(within(none.dialog).queryByText("Download a copy")).toBeNull();
  });

  it("says Saving", () => {
    const { dialog } = open({ state: "saving", onDownload: download });
    expect(dialog).toHaveAccessibleName("Saving");
    expect(dialog).toHaveTextContent(
      "Your latest change is on its way to the project file.",
    );
    expect(actions(dialog)).toContain("Download a copy");
  });

  it("says what is waiting for a host", () => {
    const { dialog } = open({
      state: "offline",
      waiting: 2,
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Not saved yet");
    expect(dialog).toHaveTextContent(
      "2 changes are waiting to send. They are kept on this device and send on their own.",
    );
    expect(actions(dialog)).toContain("Download a copy");
    expect(actions(dialog)).not.toContain("Retry");
  });

  it("says what is waiting to send to the host for a guest", () => {
    const { dialog } = open({
      state: "waiting",
      waiting: 2,
    });
    expect(dialog).toHaveAccessibleName("Not saved yet");
    expect(dialog).toHaveTextContent(
      "2 changes are waiting to send to the host. They are kept on this device and send on their own.",
    );
  });

  it("says one waiting change for a guest in the singular", () => {
    const { dialog } = open({ state: "waiting", waiting: 1 });
    expect(dialog).toHaveTextContent(
      "1 change is waiting to send to the host. It is kept on this device and sends on its own.",
    );
  });

  it.each([
    ["device", "You're offline."],
    ["host", "The host can't be reached."],
  ] as const)("says away when the %s is the cause", (cause, lead) => {
    const { dialog } = open({
      state: "away",
      cause,
      waiting: 2,
    });
    expect(dialog).toHaveAccessibleName("Not saved yet");
    expect(dialog).toHaveTextContent(
      `${lead} 2 changes are kept on this device. This page keeps trying.`,
    );
    expect(within(dialog).queryByText("Retry")).toBeNull();
  });

  it("says away with nothing waiting", () => {
    const { dialog } = open({ state: "away", cause: "host" });
    expect(dialog).toHaveTextContent(
      "The host can't be reached. This page keeps trying.",
    );
    expect(dialog).not.toHaveTextContent("kept on this device");
  });

  it("says the saved copy is read-only, with what waits", () => {
    const { dialog } = open({
      state: "unreachable",
      waiting: 2,
    });
    expect(dialog).toHaveAccessibleName("Saved copy");
    expect(dialog).toHaveTextContent(
      `${SAVED_COPY} 2 changes are waiting to send.`,
    );
  });

  it.each(["blocked", "full"] as const)(
    "says why nothing is kept when it is %s",
    (storageCause) => {
      const { dialog } = open({
        state: "unkept",
        storageCause,
      });
      expect(dialog).toHaveAccessibleName("Not kept on this device");
      expect(dialog).toHaveTextContent(storageSentence(storageCause));
    },
  );

  it("says an unknown last change can be sent again, with Retry and Download", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unknown",
      kept: true,
      action: { kind: "retry", run },
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Not saved yet");
    expect(dialog).toHaveTextContent(
      "We can't tell if your last change was saved. It is kept on this device. Retry sends it again.",
    );
    expect(actions(dialog)).toEqual(
      expect.arrayContaining(["Retry", "Download a copy"]),
    );
    expect(within(dialog).queryByText("Open Needs attention")).toBeNull();
  });

  it("points an unknown last change at Needs attention when it cannot be sent again", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unknown",
      action: { kind: "attention", run },
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Not saved yet");
    expect(dialog).toHaveTextContent(
      "We can't tell if your last change was saved. Needs attention shows what to check.",
    );
    expect(actions(dialog)).toEqual(
      expect.arrayContaining(["Open Needs attention", "Download a copy"]),
    );
    expect(within(dialog).queryByText("Retry")).toBeNull();
  });

  it("says unreadable kept changes are read again by Retry", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unreadable",
      action: { kind: "retry", run },
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Save failed");
    expect(dialog).toHaveTextContent(
      "The changes kept on this device can't be read. Retry reads them again.",
    );
    expect(actions(dialog)).toEqual(
      expect.arrayContaining(["Retry", "Download a copy"]),
    );
  });

  it("says the project cannot be saved, with the reason and only Open Needs attention", () => {
    const { dialog } = open({
      state: "failed",
      failure: "project-unavailable",
      reason: "The file is damaged.",
      action: { kind: "attention", run },
    });
    expect(dialog).toHaveAccessibleName("Project can't be saved");
    expect(dialog).toHaveTextContent(
      "The project file is missing or damaged, so nothing can be saved. The file is damaged.",
    );
    expect(within(dialog).queryByText("Retry")).toBeNull();
    expect(
      within(dialog).getByRole("button", { name: "Open Needs attention" }),
    ).toBeInTheDocument();
  });

  it("offers no action when none is given", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unreadable",
    });
    expect(within(dialog).queryByText("Retry")).toBeNull();
    expect(within(dialog).queryByText("Open Needs attention")).toBeNull();
  });
});

describe("SavePopover actions", () => {
  it("runs Retry, closes, and leaves focus on the light", async () => {
    const { light } = open({
      state: "failed",
      failure: "unreadable",
      action: { kind: "retry", run },
    });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Retry" })).toHaveFocus(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(run).toHaveBeenCalledOnce();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(light).toHaveFocus();
  });

  it("runs Open Needs attention and closes", () => {
    open({
      state: "failed",
      failure: "unknown",
      action: { kind: "attention", run },
    });
    fireEvent.click(
      screen.getByRole("button", { name: "Open Needs attention" }),
    );
    expect(run).toHaveBeenCalledOnce();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("starts focus on the first action, else on Close", async () => {
    const withAction = open({
      state: "failed",
      failure: "unknown",
      action: { kind: "attention", run },
    });
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Open Needs attention" }),
      ).toHaveFocus(),
    );
    withAction.unmount();
    open({ state: "away", cause: "host" });
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus(),
    );
  });

  it("returns focus to the light on Escape", () => {
    const { light } = open({ state: "away", cause: "host", waiting: 1 });
    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: "Escape",
    });
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(light).toHaveFocus();
  });

  it("returns focus to the light on Close", () => {
    const { light } = open({ state: "away", cause: "host", waiting: 1 });
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(light).toHaveFocus();
  });

  it("has no live text of its own", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unreadable",
      action: { kind: "retry", run },
      onDownload: download,
    });
    expect(within(dialog).queryByRole("status")).toBeNull();
    expect(within(dialog).queryByRole("alert")).toBeNull();
    expect(dialog.querySelector("[aria-live]")).toBeNull();
  });

  it("has no axe violations open", async () => {
    const { dialog } = open({
      state: "failed",
      failure: "unreadable",
      action: { kind: "retry", run },
      onDownload: download,
    });
    await expectNoA11yViolations(dialog);
  });
});

describe("SavePopover Download a copy", () => {
  it("says what the copy is, and that waiting changes are not in it", () => {
    const { dialog } = open({
      state: "offline",
      waiting: 2,
      onDownload: download,
    });
    expect(dialog).toHaveTextContent(COPY_NOTE);
    expect(dialog).toHaveTextContent(
      "2 changes waiting to send are not in this copy.",
    );
    expect(dialog).toHaveTextContent(
      "To use it, unzip it into a new, empty folder.",
    );
  });

  it("leaves out the waiting note when nothing waits", () => {
    const { dialog } = open({ state: "saved", onDownload: download });
    expect(dialog).toHaveTextContent(COPY_NOTE);
    expect(dialog).not.toHaveTextContent("not in this copy");
  });

  it("says the last change may be missing when it is unknown", () => {
    const { dialog } = open({
      state: "failed",
      failure: "unknown",
      action: { kind: "attention", run },
      onDownload: download,
    });
    expect(dialog).toHaveTextContent(
      "Your last change may not be in this copy.",
    );
  });

  it("calls the download", async () => {
    const { dialog } = open({ state: "saved", onDownload: download });
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Download a copy" }),
      );
    });
    expect(download).toHaveBeenCalledOnce();
  });

  it("shows an error line, and keeps the popover open, when the copy fails", async () => {
    download.mockRejectedValue(new Error("no"));
    const { dialog } = open({ state: "saved", onDownload: download });
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Download a copy" }),
      );
    });
    expect(screen.getByRole("dialog")).toHaveTextContent(
      "Couldn't download a copy. Try again.",
    );
    const panel = screen.getByRole("dialog");
    expect(within(panel).getByRole("alert")).toHaveTextContent(
      "Couldn't download a copy. Try again.",
    );
    expect(within(panel).queryByRole("status")).toBeNull();
  });

  it("offers no Download without onDownload", () => {
    const { dialog } = open({ state: "saved" });
    expect(within(dialog).queryByText("Download a copy")).toBeNull();
    expect(dialog).not.toHaveTextContent(COPY_NOTE);
  });

  it("says nothing about a copy in the desktop app, and what is not in the file yet", () => {
    mocks.tauri = true;
    const { dialog } = open({
      state: "offline",
      waiting: 2,
      onDownload: download,
    });
    expect(dialog).toHaveTextContent(
      "Shows episode.sharecut in its folder: the project file as last saved, your edits, not the audio.",
    );
    expect(dialog).toHaveTextContent(
      "2 changes waiting to send are not in the file yet.",
    );
    expect(dialog).not.toHaveTextContent("this copy");
  });

  it("says an unknown last change may not be in the file yet in the desktop app", () => {
    mocks.tauri = true;
    const { dialog } = open({
      state: "failed",
      failure: "unknown",
      kept: true,
      action: { kind: "retry", run },
      onDownload: download,
    });
    expect(dialog).toHaveTextContent(
      "Your last change may not be in the file yet.",
    );
    expect(dialog).not.toHaveTextContent("this copy");
  });

  it("names a failed Reveal in the desktop app", async () => {
    mocks.tauri = true;
    download.mockRejectedValue(new Error("no"));
    const { dialog } = open({ state: "saved", onDownload: download });
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Show the project file" }),
      );
    });
    expect(within(dialog).getByRole("alert")).toHaveTextContent(
      "Couldn't show the project file. Try again.",
    );
  });

  it("shows the project file in the desktop app instead", async () => {
    mocks.tauri = true;
    const { dialog } = open({ state: "saved", onDownload: download });
    expect(within(dialog).queryByText("Download a copy")).toBeNull();
    expect(dialog).toHaveTextContent(
      "Copy the whole episode folder somewhere safe to keep this version.",
    );
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Show the project file" }),
      );
    });
    expect(download).toHaveBeenCalledOnce();
  });
});

describe("SavePopover focus", () => {
  it("keeps focus in the dialog when the focused Retry goes away", () => {
    const view = render(
      <SaveIndicator
        state="failed"
        failure="unknown"
        kept
        action={{ kind: "retry", run }}
        onDownload={download}
      />,
    );
    fireEvent.click(screen.getAllByRole("button")[0] as HTMLElement);
    const dialog = screen.getByRole("dialog");
    const retry = within(dialog).getByRole("button", { name: "Retry" });
    act(() => retry.focus());
    expect(retry).toHaveFocus();
    view.rerender(<SaveIndicator state="saved" onDownload={download} />);
    expect(retry).not.toBeInTheDocument();
    expect(dialog.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).toBe(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
  });

  it("moves focus to Close when the focused Download goes away", () => {
    const view = render(
      <SaveIndicator state="offline" waiting={2} onDownload={download} />,
    );
    fireEvent.click(screen.getAllByRole("button")[0] as HTMLElement);
    const dialog = screen.getByRole("dialog");
    const copy = within(dialog).getByRole("button", {
      name: "Download a copy",
    });
    act(() => copy.focus());
    view.rerender(<SaveIndicator state="away" cause="device" waiting={2} />);
    expect(copy).not.toBeInTheDocument();
    expect(document.activeElement).toBe(
      within(dialog).getByRole("button", { name: "Close" }),
    );
  });
});

describe("SavePopover download lifecycle", () => {
  it("forgets a failed Download's alert when the popover closes", async () => {
    download.mockRejectedValue(new Error("no"));
    const { dialog, light } = open({ state: "saved", onDownload: download });
    await act(async () => {
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Download a copy" }),
      );
    });
    expect(within(dialog).getByRole("alert")).toBeInTheDocument();
    fireEvent.keyDown(document.activeElement ?? document.body, {
      key: "Escape",
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(light);
    const again = screen.getByRole("dialog");
    expect(within(again).queryByRole("alert")).toBeNull();
    expect(again).not.toHaveTextContent("Couldn't");
  });

  it("clears a failed Download's alert when Download is pressed again", async () => {
    download.mockRejectedValueOnce(new Error("no"));
    const { dialog } = open({ state: "saved", onDownload: download });
    const button = within(dialog).getByRole("button", {
      name: "Download a copy",
    });
    await act(async () => {
      fireEvent.click(button);
    });
    expect(within(dialog).getByRole("alert")).toBeInTheDocument();
    let finish: () => void = () => undefined;
    download.mockImplementation(
      () =>
        new Promise<undefined>(
          (resolve) => (finish = () => resolve(undefined)),
        ),
    );
    fireEvent.click(button);
    expect(within(dialog).queryByRole("alert")).toBeNull();
    await act(async () => finish());
    expect(within(dialog).queryByRole("alert")).toBeNull();
  });

  it("starts one Download for two quick presses and marks the button busy", async () => {
    let finish: () => void = () => undefined;
    download.mockImplementation(
      () =>
        new Promise<undefined>(
          (resolve) => (finish = () => resolve(undefined)),
        ),
    );
    const { dialog } = open({ state: "saved", onDownload: download });
    const button = within(dialog).getByRole("button", {
      name: "Download a copy",
    });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(download).toHaveBeenCalledOnce();
    expect(button).toHaveAttribute("aria-busy", "true");
    await act(async () => finish());
    expect(button).not.toHaveAttribute("aria-busy");
    fireEvent.click(button);
    expect(download).toHaveBeenCalledTimes(2);
  });

  it("aborts the signal it passed when the popover closes, and shows no error", async () => {
    let seen: AbortSignal | undefined;
    download.mockImplementation(
      (signal: AbortSignal) =>
        new Promise<undefined>((_resolve, reject) => {
          seen = signal;
          signal.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    const { dialog, light } = open({ state: "saved", onDownload: download });
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
    expect(seen?.aborted).toBe(false);
    await act(async () => {
      fireEvent.keyDown(document.activeElement ?? document.body, {
        key: "Escape",
      });
    });
    expect(seen?.aborted).toBe(true);
    fireEvent.click(light);
    expect(within(screen.getByRole("dialog")).queryByRole("alert")).toBeNull();
  });

  it("aborts when the light unmounts", () => {
    let seen: AbortSignal | undefined;
    download.mockImplementation((signal: AbortSignal) => {
      seen = signal;
      return new Promise<undefined>(() => undefined);
    });
    const { dialog, unmount } = open({ state: "saved", onDownload: download });
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Download a copy" }),
    );
    unmount();
    expect(seen?.aborted).toBe(true);
  });
});

describe("SavePopover just now", () => {
  it("reads Saved just now, then All changes saved once a minute has passed", () => {
    vi.useFakeTimers();
    vi.setSystemTime(100_000);
    const { dialog } = open({
      state: "saved",
      savedAtMs: 100_000 - 5_000,
      onDownload: download,
    });
    expect(dialog).toHaveAccessibleName("Saved just now");
    act(() => {
      vi.advanceTimersByTime(54_000);
    });
    expect(dialog).toHaveAccessibleName("Saved just now");
    act(() => {
      vi.advanceTimersByTime(7_000);
    });
    expect(dialog).toHaveAccessibleName("All changes saved");
  });
});

describe("SavePopover description", () => {
  it("describes the dialog with its body", () => {
    const { dialog } = open({ state: "saving" });
    expect(dialog).toHaveAccessibleDescription(
      "Your latest change is on its way to the project file.",
    );
  });
});

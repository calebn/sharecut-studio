import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { pickVideoPaths, type VideoPickResult } from "../api";
import { ModelsContext } from "../models/useModels";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { PickPathsButton } from "./PickPathsButton";
import { addPaths } from "./videoIngestLabels";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  pickVideoPaths: vi.fn(),
}));

const pick = vi.mocked(pickVideoPaths);

function view(
  onPicked: (paths: readonly string[]) => void,
  {
    key = "/a",
    canPickFolder = true,
    busy = false,
    scansNext = false,
  }: {
    key?: string;
    canPickFolder?: boolean;
    busy?: boolean;
    scansNext?: boolean;
  } = {},
) {
  return (
    <ModelsContext.Provider
      value={{
        ...modelsApi({ status: modelStatus(registryRows()) }),
        canPickFolder,
      }}
    >
      <PickPathsButton
        key={key}
        what={scansNext ? "folder" : "files"}
        scansNext={scansNext}
        label="Choose files"
        busy={busy}
        onPicked={onPicked}
      />
    </ModelsContext.Provider>
  );
}

beforeEach(() => pick.mockReset());

describe("PickPathsButton", () => {
  it("opens one window, keeps the keyboard's place, and answers the field as it is by then", async () => {
    let answer!: (result: VideoPickResult) => void;
    pick.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const before = vi.fn();
    const now = vi.fn();
    const user = userEvent.setup();
    const { rerender } = render(view(before));
    const button = screen.getByRole("button", { name: "Choose files" });
    await user.click(button);
    await user.click(button);
    expect(pick).toHaveBeenCalledTimes(1);
    expect(button).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status")).toHaveTextContent("It may be behind");
    rerender(view(now));
    answer({ paths: ["/a/1.mov"] });
    await waitFor(() => expect(now).toHaveBeenCalledWith(["/a/1.mov"]));
    expect(before).not.toHaveBeenCalled();
    expect(button).not.toHaveAttribute("aria-busy");
    expect(button).toHaveFocus();
  });

  it("drops the answer for a project that was left", async () => {
    let answer!: (result: VideoPickResult) => void;
    pick.mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const picked = vi.fn();
    const user = userEvent.setup();
    const { rerender } = render(view(picked));
    await user.click(screen.getByRole("button", { name: "Choose files" }));
    rerender(view(picked, { key: "/b" }));
    answer({ paths: ["/a/1.mov"] });
    await Promise.resolve();
    await Promise.resolve();
    expect(picked).not.toHaveBeenCalled();
  });

  it("says what to do without a window, says why it failed, and stays quiet after Cancel", async () => {
    const user = userEvent.setup();
    const picked = vi.fn();
    render(view(picked));
    const button = screen.getByRole("button", { name: "Choose files" });
    pick.mockResolvedValueOnce({ unavailable: true });
    await user.click(button);
    expect(
      await screen.findByText(
        "The file window didn't open. Type the path instead.",
      ),
    ).toBeInTheDocument();
    pick.mockRejectedValueOnce(new Error("A file dialog is already open"));
    await user.click(button);
    expect(
      await screen.findByText("A file dialog is already open"),
    ).toBeInTheDocument();
    pick.mockResolvedValueOnce({ cancelled: true });
    await user.click(button);
    await waitFor(() =>
      expect(screen.queryByText("A file dialog is already open")).toBeNull(),
    );
    expect(picked).not.toHaveBeenCalled();
  });

  it("isn't there on a device without file windows", () => {
    render(view(vi.fn(), { canPickFolder: false }));
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("takes the keyboard back once the folder is scanned", async () => {
    pick.mockResolvedValue({ paths: ["/a"] });
    const user = userEvent.setup();
    const picked = vi.fn();
    const { rerender } = render(view(picked, { scansNext: true }));
    const button = screen.getByRole("button", { name: "Choose files" });
    await user.click(button);
    await waitFor(() => expect(picked).toHaveBeenCalled());
    rerender(view(picked, { busy: true, scansNext: true }));
    button.blur();
    rerender(view(picked, { scansNext: true }));
    expect(button).toHaveFocus();
  });

  it("adds paths once, one a line", () => {
    expect(addPaths("", ["/a.mov"])).toBe("/a.mov");
    expect(addPaths(" /a.mov \n\n/b.mov", ["/b.mov", "/c, 2.mov"])).toBe(
      "/a.mov\n/b.mov\n/c, 2.mov",
    );
  });
});

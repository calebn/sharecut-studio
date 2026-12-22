import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import { COMMENTER_CAPABILITIES } from "../../../test/fixtures";
import { seedScript } from "../../../test/scriptHostKit";
import { selectWord } from "../../../test/selectWord";
import { ScriptHost } from "./ScriptHost";

const seekTransport = vi.hoisted(() => vi.fn());
vi.mock("../../../commands/seek", () => ({ seekTransport }));

const EDITOR = [...COMMENTER_CAPABILITIES, "edit"];
const word = (name: string) => screen.getByRole("button", { name });
const speakers = () =>
  screen.queryAllByRole("button", { name: /change speaker/ });
const fixOpens = async () => {
  await userEvent.click(word("show"));
  await userEvent.keyboard("{F2}");
  return screen.queryByRole("textbox") !== null;
};

beforeEach(() => {
  seekTransport.mockReset();
});

describe("ScriptHost host", () => {
  it("offers everything and labels nobody a guest", async () => {
    seedScript();
    render(<ScriptHost />);
    expect(screen.queryByText(/Read only/)).toBeNull();
    expect(speakers().length).toBeGreaterThan(0);
    expect(await fixOpens()).toBe(true);
  });

  it("offers Replace in the Find bar", async () => {
    seedScript();
    render(<ScriptHost />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find in transcript" }),
    );
    expect(
      screen.getByRole("button", { name: "Show replace" }),
    ).toBeInTheDocument();
  });
});

describe("ScriptHost guest matrix", () => {
  it("lets a viewer read and seek, and nothing else", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "view",
      shareCapabilities: ["play", "view"],
    });
    render(<ScriptHost />);
    expect(screen.getByText("Read only")).toBeInTheDocument();
    await userEvent.click(word("back"));
    expect(seekTransport).toHaveBeenCalledWith(10.5, { shownOn: ["script"] });
    expect(useDawStore.getState().selection).toBeNull();
    expect(speakers()).toHaveLength(0);
    expect(
      screen.queryByRole("button", { name: /unsure words?, go to/ }),
    ).toBeNull();
    expect(await fixOpens()).toBe(false);
  });

  it("shows a viewer no Clear selection for a selection the store already holds", () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "view",
      shareCapabilities: ["play", "view"],
    });
    useDawStore.getState().setSelection(
      {
        kind: "transcriptRange",
        trackId: "host",
        startWordIndex: 1,
        endWordIndex: 2,
      },
      null,
    );
    render(<ScriptHost />);
    expect(
      document.querySelectorAll("[data-selected].sys-script-word"),
    ).toHaveLength(2);
    expect(
      screen.queryByRole("button", { name: "Clear selection" }),
    ).toBeNull();
  });

  it("lets a commenter select and find, but not fix or replace", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    render(<ScriptHost />);
    expect(
      screen.getByText("You can comment and suggest edits"),
    ).toBeInTheDocument();
    await selectWord(userEvent, word("back"));
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "transcriptRange",
      startWordIndex: 1,
    });
    expect(speakers()).toHaveLength(0);
    expect(await fixOpens()).toBe(false);
    await userEvent.click(
      screen.getByRole("button", { name: "Find in transcript" }),
    );
    expect(screen.getByRole("search")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show replace" })).toBeNull();
  });

  it("labels a comment-without-suggest set comment-only, and selects nothing", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "comment",
      shareCapabilities: ["play", "view", "comment", "reply"],
    });
    render(<ScriptHost />);
    expect(screen.getByText("Read only · you can comment")).toBeInTheDocument();
    await userEvent.click(word("back"));
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("labels a frozen Commenter's Script a published copy, and selects nothing", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
      frozenReview: true,
    });
    render(<ScriptHost />);
    expect(
      screen.getByText("Published copy · you can comment"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Read only/)).toBeNull();
    await userEvent.click(word("back"));
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("lets an edit-share guest select, rename speakers, fix text and replace", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: EDITOR,
    });
    render(<ScriptHost />);
    expect(screen.queryByText(/Read only/)).toBeNull();
    await selectWord(userEvent, word("back"));
    expect(useDawStore.getState().selection?.kind).toBe("transcriptRange");
    expect(speakers().length).toBeGreaterThan(0);
    expect(await fixOpens()).toBe(true);
    await userEvent.keyboard("{Escape}");
    await userEvent.click(
      screen.getByRole("button", { name: "Find in transcript" }),
    );
    expect(
      screen.getByRole("button", { name: "Show replace" }),
    ).toBeInTheDocument();
  });

  it("passes no select when the share cannot change ranges, whatever the guest mode", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: ["play", "view"],
    });
    render(<ScriptHost />);
    await userEvent.click(word("back"));
    expect(useDawStore.getState().selection).toBeNull();
    expect(screen.getByText("Read only")).toBeInTheDocument();
  });
});

describe("ScriptHost guest tap on a phone", () => {
  it.each([
    ["a viewer", "view", ["play", "view"], false],
    ["a comment-only link", "comment", ["play", "view", "comment"], false],
    ["a suggest link", "comment", COMMENTER_CAPABILITIES, true],
  ] as const)(
    "offers Select or not to %s",
    async (_who, guestMode, capabilities, offered) => {
      seedScript({
        projectPath: "share:abc",
        guestMode,
        shareCapabilities: [...capabilities],
      });
      useDawStore.setState({ shellBreakpoint: "phone", tappedWord: null });
      render(<ScriptHost />);
      await userEvent.click(word("back"));
      expect(useDawStore.getState().tappedWord !== null).toBe(offered);
    },
  );
});

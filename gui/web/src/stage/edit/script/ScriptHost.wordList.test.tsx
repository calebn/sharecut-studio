import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { suggestGlossaryEntry } from "../../../api";
import { useDawStore } from "../../../state/dawStore";
import { resetFeedbackRepeatForTests } from "../../../state/uiSlice";
import { seedScript } from "../../../test/scriptHostKit";
import { selectWord } from "../../../test/selectWord";
import { forgetWordListOffersForTests } from "../../../transcript/wordListOffer";
import { ScriptHost } from "./ScriptHost";

const submitWordCorrection = vi.hoisted(() => vi.fn());
vi.mock("../../../transcript/wordCorrection", () => ({ submitWordCorrection }));
vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));
vi.mock("../../../api", async (original) => ({
  ...(await original<typeof import("../../../api")>()),
  suggestGlossaryEntry: vi.fn(),
  addGlossaryEntry: vi.fn(),
  removeGlossaryEntry: vi.fn(),
}));

const ENTRY = {
  id: "entry-1",
  match: "friends",
  replace: "friends!",
  match_type: "word" as const,
  scope: "episode" as const,
  added_at: "2026-01-01T00:00:00Z",
};
const YES = {
  suggest: true,
  reason: null,
  already: false,
  entry: ENTRY,
  occurrences: 1,
  scope: "episode" as const,
};

const word = (name: string) => screen.getByRole("button", { name });
const toast = () => useDawStore.getState().feedbackToast;

async function fixFriends(keys: string) {
  await selectWord(userEvent, word("friends"));
  await userEvent.keyboard("{Enter}");
  await userEvent.type(
    screen.getByRole("textbox", { name: /^Fix text/ }),
    keys,
  );
}

beforeEach(() => {
  forgetWordListOffersForTests();
  resetFeedbackRepeatForTests();
  submitWordCorrection.mockReset().mockResolvedValue("h1");
  vi.mocked(suggestGlossaryEntry)
    .mockReset()
    .mockResolvedValue({ ...YES, suggest: false, reason: "common_word" });
  seedScript();
  useDawStore.setState({ feedbackToast: null });
});

describe("Fix text and the word list", () => {
  it("keeps the plain toast when the server declines", async () => {
    render(<ScriptHost />);
    await fixFriends("!{Enter}");
    await act(async () => {});
    expect(toast()).toMatchObject({
      message: "Text fixed: friends!",
      action: null,
    });
    expect(suggestGlossaryEntry).toHaveBeenCalledWith(
      "/tmp/ep",
      "friends",
      "friends!",
      expect.any(AbortSignal),
    );
  });

  it("adds Add to word list to the fix toast and keeps Undo", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    render(<ScriptHost />);
    await fixFriends("!{Enter}");
    await act(async () => {});
    expect(toast()).toMatchObject({
      message: "Text fixed: friends!",
      undo: "h1",
      action: { label: "Add to word list" },
    });
  });

  it("hands the toast the word's own stop to return focus to, without moving focus", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    render(<ScriptHost />);
    await fixFriends("!{Enter}");
    await act(async () => {});
    const stop = toast()?.returnFocus?.();
    expect(stop).toBeInstanceOf(HTMLElement);
    expect(stop?.closest(".sys-script-body")).not.toBeNull();
    expect(stop?.textContent).toMatch(/friends/);
  });

  it("closes the field and jumps on Tab before suggest answers", async () => {
    vi.mocked(suggestGlossaryEntry).mockReturnValue(new Promise(() => {}));
    render(<ScriptHost />);
    await fixFriends("!{Tab}");
    await act(async () => {});
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(word("to (unsure, selected)")).toHaveFocus();
  });

  it("offers on a Tab commit too", async () => {
    vi.mocked(suggestGlossaryEntry).mockResolvedValue(YES);
    render(<ScriptHost />);
    await fixFriends("!{Tab}");
    await act(async () => {});
    expect(toast()?.action?.label).toBe("Add to word list");
  });

  it("aborts the request and offers nothing when the fix fails", async () => {
    let signal: AbortSignal | undefined;
    vi.mocked(suggestGlossaryEntry).mockImplementation((...args) => {
      signal = args[3];
      return new Promise(() => {});
    });
    submitWordCorrection.mockRejectedValue(new Error("Refused."));
    render(<ScriptHost />);
    await fixFriends("!{Enter}");
    await act(async () => {});
    expect(signal?.aborted).toBe(true);
    expect(toast()?.action ?? null).toBeNull();
  });

  it("sends no word list request for an Editor guest", async () => {
    seedScript({
      projectPath: "share:abc",
      guestMode: "edit",
      shareCapabilities: ["play", "view", "comment", "edit"],
    });
    render(<ScriptHost />);
    await fixFriends("!{Enter}");
    await act(async () => {});
    expect(suggestGlossaryEntry).not.toHaveBeenCalled();
    expect(toast()).toMatchObject({
      message: "Text fixed: friends!",
      action: null,
    });
  });
});

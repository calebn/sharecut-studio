import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { ScriptHost } from "./ScriptHost";

const preview = vi.hoisted(() => vi.fn());
const replace = vi.hoisted(() => vi.fn());
vi.mock("../../../api", async (o) => ({
  ...(await o<typeof import("../../../api")>()),
  previewTranscriptReplacement: preview,
  replaceTranscriptMatches: replace,
}));
beforeEach(() => {
  const row = {
    track_id: "host",
    source_id: null,
    start_word_index: 0,
    end_word_index: 0,
    before: "Maya",
    after: "",
    start: 10,
    end: 10.4,
    retimes_words: false,
  };
  preview.mockResolvedValue({
    matches: [row],
    count: 1,
    skipped_words: 0,
    preview_token: "t",
  });
  replace.mockResolvedValue({ type: "Applied", history_head_id: "h1" });
  useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  seedScript({
    utterances: [
      scriptUtterance("host", "Maya", [
        scriptWord("Maya", 0, 10),
        scriptWord("one", 1, 11),
      ]),
    ],
  });
});
for (const name of ["Replace", "Replace all"]) {
  it(`${name}: the toast offers Undo`, async () => {
    render(<ScriptHost />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find in transcript" }),
    );
    await userEvent.type(
      screen.getByRole("searchbox", { name: "Find" }),
      "maya",
    );
    await userEvent.click(screen.getByRole("button", { name: "Show replace" }));
    await userEvent.type(
      screen.getByRole("textbox", { name: "Replace with" }),
      "Maia",
    );
    await userEvent.click(screen.getByRole("button", { name }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toMatch(/^Replaced/),
    );
    expect(useDawStore.getState().feedbackToast?.undo).toBe("h1");
  });
}

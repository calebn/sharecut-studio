import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { listGlossaryEntries } from "../../api";
import { execute } from "../../commands/execute";
import { setWordListApplying } from "../../commands/wordListApplying";
import { useDawStore } from "../../state/dawStore";
import { LearnedWordsHost } from "./LearnedWordsHost";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  listGlossaryEntries: vi.fn(),
}));

vi.mock("../../commands/execute", () => ({ execute: vi.fn() }));

const list = vi.mocked(listGlossaryEntries);
const run = vi.mocked(execute);

beforeEach(() => {
  vi.clearAllMocks();
  run.mockResolvedValue({ status: "ok" });
  list.mockResolvedValue({
    scope: "episode",
    limit: 200,
    entries: [
      {
        id: "w1",
        match: "wazoo",
        replace: "Wazzu",
        match_type: "word",
        scope: "episode",
        added_at: "2026-01-01T00:00:00Z",
        active: true,
      },
    ],
  });
});

describe("LearnedWordsHost", () => {
  it("loads and shows the words of the open episode for the host", async () => {
    useDawStore.setState({ projectPath: "/tmp/ep", projectEpoch: 1 });
    render(<LearnedWordsHost />);
    expect(screen.getByRole("heading", { name: "Word list" })).toBeTruthy();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Remove “wazoo → Wazzu”/ }),
      ).toBeTruthy(),
    );
    expect(list).toHaveBeenCalledTimes(1);
  });

  it.each(["share:abc", "record:abc"])(
    "renders nothing and sends no request for the key %s",
    (key) => {
      useDawStore.setState({ projectPath: key, projectEpoch: 1 });
      const { container } = render(<LearnedWordsHost />);
      expect(container.firstChild).toBeNull();
      expect(list).not.toHaveBeenCalled();
    },
  );

  it("sends the apply command from the button and loads the list again", async () => {
    useDawStore.setState({
      projectPath: "/tmp/ep",
      projectEpoch: 1,
      pipelineJob: null,
    });
    render(<LearnedWordsHost />);
    const button = await screen.findByRole("button", {
      name: "Apply to transcript",
    });
    let finish!: () => void;
    run.mockImplementationOnce(() => {
      setWordListApplying(true);
      return new Promise((resolve) => {
        finish = () => {
          setWordListApplying(false);
          resolve({ status: "ok" });
        };
      });
    });
    await userEvent.click(button);
    expect(run).toHaveBeenCalledWith("transcript.applyWordList", {});
    act(() => finish());
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it("holds the button with its reason while a pipeline run is going", async () => {
    useDawStore.setState({
      projectPath: "/tmp/ep",
      projectEpoch: 1,
      pipelineJob: { id: "j", kind: "pipeline", status: "running" } as never,
    });
    render(<LearnedWordsHost />);
    const button = await screen.findByRole("button", {
      name: "Apply to transcript",
    });
    expect(button.getAttribute("aria-disabled")).toBe("true");
    await userEvent.click(button);
    expect(run).not.toHaveBeenCalled();
  });
});

describe("LearnedWordsHost scope", () => {
  const many = Array.from({ length: 8 }, (_, at) => ({
    id: `w${at}`,
    match: `heard ${at}`,
    replace: `Fixed ${at}`,
    match_type: "word" as const,
    scope: "episode" as const,
    added_at: `2026-01-${String(20 - at).padStart(2, "0")}T00:00:00Z`,
    active: true,
  }));

  it.each([
    ["epoch", { projectEpoch: 2 }],
    ["path", { projectPath: "/tmp/other" }],
  ])("resets the query and Show all when the %s changes", async (_n, next) => {
    list.mockResolvedValue({ scope: "episode", limit: 200, entries: many });
    useDawStore.setState({ projectPath: "/tmp/ep", projectEpoch: 1 });
    render(<LearnedWordsHost />);
    const box = await screen.findByRole("searchbox", {
      name: "Search the word list",
    });
    await userEvent.type(box, "heard 1");
    await userEvent.clear(box);
    await userEvent.click(screen.getByRole("button", { name: /Show all 8/ }));
    await userEvent.type(box, "heard");
    act(() => useDawStore.setState(next));
    const again = await screen.findByRole("searchbox", {
      name: "Search the word list",
    });
    expect((again as HTMLInputElement).value).toBe("");
    expect(
      await screen.findByRole("button", { name: "Show all 8 words" }),
    ).toBeTruthy();
  });
});

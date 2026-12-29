import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import type { DownloadOutcome } from "../../models/types";
import { at } from "../../test/at";
import {
  defaultModelsWrapper,
  modelStatus,
  registryRows,
  renderWithModels,
} from "../../test/renderWithModels";
import {
  UNSUPPORTED_SENTENCE,
  UNSUPPORTED_STATUS,
} from "../../test/unsupportedStatus";
import { ROWS } from "./prepareFixture";
import { ReadyList, type ReadyRowData } from "./ReadyList";
import * as stories from "./ReadyList.stories";

function settle(
  rows: readonly ReadyRowData[],
  state: ReadyRowData["state"],
): ReadyRowData[] {
  return rows.map((row) =>
    row.action || row.body
      ? {
          ...row,
          state,
          action: undefined,
          body: undefined,
          details: undefined,
        }
      : row,
  );
}

describe("ReadyList", () => {
  it("draws the Prepare audio row as the filled primary", () => {
    render(<ReadyList rows={ROWS.notStarted} onAction={vi.fn()} />);
    expect(
      screen.getByRole("button", { name: "Prepare audio, Transcribe" }),
    ).toHaveClass("primary");
  });

  it.each([
    "hear",
    "looks-right",
    "undo-move",
    "keep-fixes",
    "replace",
    "skip",
    "include",
  ] as const)("draws a queued %s action outlined", (run) => {
    const rows: ReadyRowData[] = [
      {
        id: "transcribe",
        state: "queued",
        title: "Transcribe",
        action: { label: "Act", run },
      },
    ];
    render(<ReadyList rows={rows} onAction={vi.fn()} />);
    expect(
      screen.getByRole("button", { name: "Act, Transcribe" }),
    ).not.toHaveClass("primary");
  });

  it("draws Try again outlined on a row that is not queued", () => {
    const rows: ReadyRowData[] = [
      {
        id: "transcribe",
        state: "needs-you",
        title: "Transcribe",
        action: { label: "Run", run: "try-again" },
      },
    ];
    render(<ReadyList rows={rows} onAction={vi.fn()} />);
    expect(
      screen.getByRole("button", { name: "Run, Transcribe" }),
    ).not.toHaveClass("primary");
  });

  it("opens the engine text of a done row behind its Details button", async () => {
    const rows: ReadyRowData[] = [
      {
        id: "clean",
        state: "done",
        title: "Clean and level",
        detail: "Cleaned and levelled both tracks",
        details: "Clean · highpass on 2 dialogue tracks",
      },
    ];
    render(<ReadyList rows={rows} onAction={vi.fn()} />);
    expect(screen.queryByText(/highpass/)).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Details for Clean and level" }),
    );
    expect(screen.getByText(/highpass on 2/)).toBeVisible();
  });

  it("lists the five rows in a named list", () => {
    render(<ReadyList rows={ROWS.queued} onAction={vi.fn()} />);
    const list = screen.getByRole("list", { name: "Getting ready" });
    expect(within(list).getAllByRole("listitem")).toHaveLength(5);
  });

  it("opens a row that needs you and keeps it in the pipeline order", () => {
    render(<ReadyList rows={ROWS.alignCheck} onAction={vi.fn()} />);
    const items = screen.getAllByRole("listitem");
    expect(at(items, 2)).toHaveTextContent("Line up tracks");
    expect(
      within(at(items, 2)).getByRole("button", { name: /Line up tracks/ }),
    ).toHaveAttribute("aria-expanded", "true");
    expect(at(items, 2)).toHaveTextContent("Needs you: Line up tracks");
  });

  it("does not reorder the DOM when a different row needs you", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.failed} onAction={vi.fn()} />,
    );
    const before = screen.getAllByRole("listitem");
    rerender(<ReadyList rows={ROWS.alignCheck} onAction={vi.fn()} />);
    const after = screen.getAllByRole("listitem");
    expect(after).toHaveLength(before.length);
    for (const [at, item] of after.entries()) expect(item).toBe(before[at]);
    expect(
      after.map((item) => item.querySelector(".sys-status-title")?.textContent),
    ).toEqual([
      "Add audio",
      "Transcribe",
      "Line up tracks",
      "Clean and level",
      "Find suggestions",
    ]);
  });

  it("keeps the extra buttons in a labelled group in the body", async () => {
    const user = userEvent.setup();
    const onAction = vi.fn();
    render(<ReadyList rows={ROWS.alignCheck} onAction={onAction} />);
    const group = screen.getByRole("group", { name: /Listen to the move/ });
    const names = within(group)
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual(["Hear it", "Looks right", "Undo move"]);
    await user.click(within(group).getByRole("button", { name: "Undo move" }));
    expect(onAction).toHaveBeenCalledWith("align", "undo-move");
  });

  it("makes Keep my fixes the default look and Replace the outlined danger button", () => {
    render(<ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveClass(
      "primary",
    );
    const replace = screen.getByRole("button", { name: "Replace" });
    expect(replace).toHaveClass("danger", "sys-danger-outline");
    expect(replace).not.toHaveClass("primary");
  });

  it("puts focus on Keep my fixes, never Replace, when the row is opened by hand", async () => {
    const user = userEvent.setup();
    render(<ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Replace" })).not.toHaveFocus();
    const row = screen.getByRole("button", { name: /Transcribe/ });
    await user.click(row);
    await user.click(row);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Replace" })).not.toHaveFocus();
  });

  it("focuses Keep my fixes, never Replace, when the question appears", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.running} onAction={vi.fn()} />,
    );
    const outside = document.createElement("button");
    document.body.append(outside);
    outside.focus();
    rerender(<ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    expect(screen.getByRole("button", { name: "Replace" })).not.toHaveFocus();
    outside.remove();
  });

  it("shows the plain cause, Try again, and the technical cause behind Details", async () => {
    const user = userEvent.setup();
    const onAction = vi.fn();
    render(<ReadyList rows={ROWS.failed} onAction={onAction} />);
    await user.click(screen.getByRole("button", { name: /^Try again/ }));
    expect(onAction).toHaveBeenCalledWith("transcribe", "try-again");
    const item = at(screen.getAllByRole("listitem"), 1);
    expect(item).toHaveTextContent("Failed: Transcribe");
    expect(item).toHaveTextContent("Not enough memory to finish");
    expect(item.querySelector("[data-state='failed']")).not.toBeNull();
    const details = screen.getByRole("button", {
      name: "Details for Transcribe",
    });
    expect(details).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/ran out of memory/)).toBeNull();
    await user.click(details);
    expect(details).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText(/ran out of memory/)).toBeVisible();
  });

  it("gives every running row a progress bar with words", () => {
    render(<ReadyList rows={ROWS.alignCheck} onAction={vi.fn()} />);
    const bar = screen.getByRole("progressbar", { name: "Clean and level" });
    expect(bar).toHaveAttribute("aria-valuetext", "30 percent");
  });

  it("draws the running row's bar from its own figure, and none without one", () => {
    const row: ReadyRowData = {
      id: "transcribe",
      state: "running",
      title: "Transcribe",
      detail: "Listening to 2 tracks, 1 of 2 done",
      progress: 0.5,
    };
    const { rerender } = render(<ReadyList rows={[row]} onAction={vi.fn()} />);
    const bar = screen.getByRole("progressbar", { name: "Transcribe" });
    expect(bar).toHaveAttribute("aria-valuenow", "50");
    expect(bar).toHaveAttribute(
      "aria-valuetext",
      "Listening to 2 tracks, 1 of 2 done",
    );
    rerender(
      <ReadyList
        rows={[
          { ...row, progress: undefined, detail: "Listening to 2 tracks" },
        ]}
        onAction={vi.fn()}
      />,
    );
    expect(screen.queryByRole("progressbar")).toBeNull();
  });

  it("holds the Model need row inside the Transcribe row, for the model and for word timing", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.needsModel} onAction={vi.fn()} />,
      { wrapper: defaultModelsWrapper },
    );
    const item = at(screen.getAllByRole("listitem"), 1);
    expect(
      within(item).getByText("Waiting for the transcription model"),
    ).toBeVisible();
    expect(
      within(item).getByText("Needs the transcription model"),
    ).toBeVisible();
    expect(
      within(item).getByRole("button", { name: "Get the transcription model" }),
    ).toBeVisible();
    rerender(<ReadyList rows={ROWS.approximateTiming} onAction={vi.fn()} />);
    expect(screen.getByText(/Word timing is approximate/)).toBeVisible();
    expect(screen.getByText("Needs word timing")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Get word timing" }),
    ).toBeVisible();
  });

  it("reads as done with the approximate note and no unavailable row on a phone", () => {
    renderWithModels(
      <ReadyList rows={ROWS.approximateTimingPhone} onAction={vi.fn()} />,
      {
        status: UNSUPPORTED_STATUS,
      },
    );
    expect(screen.getByText(/Word timing is approximate/)).toBeVisible();
    expect(screen.queryByText(UNSUPPORTED_SENTENCE)).toBeNull();
    expect(screen.queryByText("Needs word timing")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Get word timing" }),
    ).toBeNull();
  });

  it("downloads an aligner refused by a run without starting a separate re-time", async () => {
    const onAction = vi.fn();
    const { api } = renderWithModels(
      <ReadyList
        rows={[
          {
            id: "transcribe",
            state: "needs-you",
            title: "Transcribe",
            model: ROWS.approximateTiming[1].model,
          },
        ]}
        onAction={onAction}
      />,
      { status: modelStatus(registryRows()) },
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Get word timing" }),
    );
    expect(api.download).toHaveBeenCalledExactlyOnceWith(
      ["word-aligner"],
      undefined,
    );
    expect(onAction).not.toHaveBeenCalled();
  });

  it("arms the word timing re-time only from the word timing ask, not from the transcription ask", async () => {
    const user = userEvent.setup();
    const onAction = vi.fn();
    const outcome = Promise.resolve<DownloadOutcome>({ kind: "ok" });
    const download = vi.fn(() => outcome);
    const { rerender } = renderWithModels(
      <ReadyList rows={ROWS.needsModel} onAction={onAction} />,
      { status: modelStatus(registryRows()), download },
    );
    await user.click(
      screen.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(onAction).not.toHaveBeenCalled();
    rerender(<ReadyList rows={ROWS.approximateTiming} onAction={onAction} />);
    await user.click(screen.getByRole("button", { name: "Get word timing" }));
    expect(onAction).toHaveBeenCalledExactlyOnceWith(
      "transcribe",
      "get-word-timing",
      outcome,
    );
    expect(download).toHaveBeenNthCalledWith(1, ["whisper"], {
      whisperModel: "large-v3-turbo",
    });
    expect(download).toHaveBeenNthCalledWith(2, ["word-aligner"], undefined);
  });

  it("reads the running bar in words", () => {
    render(<ReadyList rows={ROWS.running} onAction={vi.fn()} />);
    expect(
      screen.getByRole("progressbar", { name: "Transcribe" }),
    ).toHaveAttribute("aria-valuetext", "2 of 3 speakers · about 1 min left");
  });

  it("keeps focus in the row when Try again removes its own button", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <ReadyList rows={ROWS.failed} onAction={vi.fn()} />,
    );
    const item = screen.getAllByRole("listitem")[1];
    screen.getByRole("button", { name: /^Try again/ }).focus();
    await user.keyboard("{Enter}");
    rerender(
      <ReadyList rows={settle(ROWS.failed, "running")} onAction={vi.fn()} />,
    );
    expect(document.activeElement).toBe(item);
  });

  it("keeps focus in the row when Keep my fixes closes the body", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />,
    );
    const item = screen.getAllByRole("listitem")[1];
    await user.click(screen.getByRole("button", { name: /Transcribe/ }));
    await user.click(screen.getByRole("button", { name: /Transcribe/ }));
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    await user.keyboard("{Enter}");
    rerender(
      <ReadyList rows={settle(ROWS.keepFixes, "done")} onAction={vi.fn()} />,
    );
    expect(document.activeElement).toBe(item);
  });

  it("does not take focus that went somewhere else", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.failed} onAction={vi.fn()} />,
    );
    screen.getByRole("button", { name: /^Try again/ }).focus();
    const outside = document.createElement("button");
    document.body.append(outside);
    outside.focus();
    rerender(
      <ReadyList rows={settle(ROWS.failed, "running")} onAction={vi.fn()} />,
    );
    expect(outside).toHaveFocus();
    outside.remove();
  });

  it("focuses Keep again when the question returns after the row left the state", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />,
    );
    const row = screen.getByRole("button", { name: /Transcribe/ });
    await user.click(row);
    await user.click(row);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    rerender(
      <ReadyList rows={settle(ROWS.keepFixes, "done")} onAction={vi.fn()} />,
    );
    const outside = document.createElement("button");
    document.body.append(outside);
    outside.focus();
    rerender(<ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toHaveFocus();
    outside.remove();
  });

  it("forgets a hand-made close when the row leaves the state, so the prompt returns open", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: /Transcribe/ }));
    expect(screen.queryByRole("button", { name: "Keep my fixes" })).toBeNull();
    rerender(
      <ReadyList rows={settle(ROWS.keepFixes, "done")} onAction={vi.fn()} />,
    );
    rerender(<ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />);
    expect(screen.getByRole("button", { name: "Keep my fixes" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Replace" })).toBeVisible();
  });

  it("keeps a hand-made close while the row stays as it is", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <ReadyList rows={ROWS.keepFixes} onAction={vi.fn()} />,
    );
    await user.click(screen.getByRole("button", { name: /Transcribe/ }));
    rerender(<ReadyList rows={[...ROWS.keepFixes]} onAction={vi.fn()} />);
    expect(screen.queryByRole("button", { name: "Keep my fixes" })).toBeNull();
  });

  it("moves focus to the next row when the focused row is removed", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.failed} onAction={vi.fn()} />,
    );
    screen.getByRole("button", { name: /^Try again/ }).focus();
    rerender(
      <ReadyList
        rows={ROWS.failed.filter((row) => row.id !== "transcribe")}
        onAction={vi.fn()}
      />,
    );
    expect(document.activeElement).toBe(screen.getAllByRole("listitem")[1]);
  });

  it("moves focus to the list when every row is removed", () => {
    const { rerender } = render(
      <ReadyList rows={ROWS.failed} onAction={vi.fn()} />,
    );
    screen.getByRole("button", { name: /^Try again/ }).focus();
    rerender(<ReadyList rows={[]} onAction={vi.fn()} />);
    expect(document.activeElement).toBe(
      screen.getByRole("list", { name: "Getting ready" }),
    );
  });

  it("shows the plan's rows as not yet, each with a Skip named by its row", async () => {
    const onAction = vi.fn();
    render(<ReadyList rows={ROWS.plan} onAction={onAction} />);
    const items = screen.getAllByRole("listitem");
    expect(items[1]).toHaveTextContent("Not yet: Transcribe");
    expect(items[1]).toHaveTextContent("Priya only · 3 kept");
    expect(screen.getAllByRole("button", { name: /^Skip, / })).toHaveLength(4);
    await userEvent.click(
      screen.getByRole("button", { name: "Skip, Clean and level" }),
    );
    expect(onAction).toHaveBeenCalledWith("clean", "skip");
  });

  it("keeps a skipped row in place and offers Include", async () => {
    const onAction = vi.fn();
    const { rerender } = render(
      <ReadyList rows={ROWS.plan} onAction={onAction} />,
    );
    const before = screen.getAllByRole("listitem");
    rerender(<ReadyList rows={ROWS.planSkipped} onAction={onAction} />);
    const after = screen.getAllByRole("listitem");
    for (const [at, item] of after.entries()) expect(item).toBe(before[at]);
    expect(after[2]).toHaveTextContent("Skipped this time");
    await userEvent.click(
      screen.getByRole("button", { name: "Include, Line up tracks" }),
    );
    expect(onAction).toHaveBeenCalledWith("align", "include");
  });

  it("shows reuse only on the row that reports it", () => {
    render(<ReadyList rows={ROWS.reused} onAction={vi.fn()} />);
    const items = screen.getAllByRole("listitem");
    expect(items[1]).toHaveTextContent("1 new · 3 reused");
    expect(items[3]).toHaveTextContent("Cleaned and levelled all 4 tracks");
  });
});

setProjectAnnotations(preview);

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("ReadyList stories", () => {
  it("queued story", async () => {
    const { canvasElement } = await show(stories.Queued);
    const list = within(canvasElement).getByRole("list", {
      name: "Getting ready",
    });
    expect(within(list).getAllByRole("listitem")).toHaveLength(5);
    expect(within(list).getAllByText("Not yet")).toHaveLength(4);
  });

  it("running story", async () => {
    const { canvasElement } = await show(stories.Running);
    const bar = within(canvasElement).getByRole("progressbar", {
      name: "Transcribe",
    });
    expect(bar).toHaveAttribute("aria-valuenow", "60");
    expect(bar).toHaveAttribute(
      "aria-valuetext",
      "2 of 3 speakers · about 1 min left",
    );
  });

  it("needs align check story", async () => {
    const { args, canvasElement } = await show(stories.NeedsAlignCheck);
    const canvas = within(canvasElement);
    const items = canvas.getAllByRole("listitem");
    const alignItem = items[2];
    if (!alignItem) throw new Error("Expected third ReadyList item");
    expect(within(alignItem).getByText("Line up tracks")).toBeVisible();
    const group = canvas.getByRole("group", { name: /Listen to the move/ });
    await storyUser.click(
      within(group).getByRole("button", { name: "Looks right" }),
    );
    expect(args.onAction).toHaveBeenCalledWith("align", "looks-right");
  });

  it("needs model story", async () => {
    const { canvasElement } = await show(stories.NeedsModel);
    const canvas = within(canvasElement);
    expect(canvas.getAllByRole("listitem")[1]).toHaveTextContent("Transcribe");
    expect(canvas.getByText("Needs the transcription model")).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Get the transcription model" }),
    ).toBeVisible();
  });

  it("model downloading story", async () => {
    const { canvasElement } = await show(stories.ModelDownloading);
    const bar = within(canvasElement).getByRole("progressbar", {
      name: "Getting the transcription model",
    });
    expect(bar).toHaveAttribute("aria-valuenow", "40");
  });

  it("keep my fixes story", async () => {
    const { args, canvasElement } = await show(stories.KeepMyFixes);
    const canvas = within(canvasElement);
    await waitFor(() =>
      expect(
        canvas.getByRole("button", { name: "Keep my fixes" }),
      ).toHaveFocus(),
    );
    expect(canvas.getByRole("button", { name: "Replace" })).toBeVisible();
    const row = canvas.getByRole("button", { name: /Transcribe/ });
    await storyUser.click(row);
    await storyUser.click(row);
    await waitFor(() =>
      expect(
        canvas.getByRole("button", { name: "Keep my fixes" }),
      ).toHaveFocus(),
    );
    await storyUser.keyboard("{Enter}");
    expect(args.onAction).toHaveBeenCalledWith("transcribe", "keep-fixes");
  });

  it("failed story", async () => {
    const { args, canvasElement } = await show(stories.Failed);
    const canvas = within(canvasElement);
    await storyUser.click(canvas.getByRole("button", { name: /^Try again/ }));
    expect(args.onAction).toHaveBeenCalledWith("transcribe", "try-again");
    expect(canvas.getByText("Not enough memory to finish")).toBeVisible();
    const details = canvas.getByRole("button", {
      name: "Details for Transcribe",
    });
    expect(details).toHaveAttribute("aria-expanded", "false");
    await storyUser.click(details);
    expect(canvas.getByText(/ran out of memory/)).toBeVisible();
  });

  it("done story", async () => {
    const { canvasElement } = await show(stories.Done);
    expect(within(canvasElement).getAllByText("Done")).toHaveLength(5);
  });

  it("done with details story", async () => {
    const { canvasElement } = await show(stories.DoneWithDetails);
    const canvas = within(canvasElement);
    await storyUser.click(
      canvas.getByRole("button", { name: "Details for Clean and level" }),
    );
    expect(canvas.getByText(/highpass on 2/)).toBeVisible();
  });

  it("approximate timing on phone story", async () => {
    const { canvasElement } = await show(stories.ApproximateTimingOnPhone);
    const canvas = within(canvasElement);
    expect(canvas.getByText(/Word timing is approximate/)).toBeVisible();
    expect(canvas.queryByText("Needs word timing")).toBeNull();
  });

  it("approximate timing story", async () => {
    const { canvasElement } = await show(stories.ApproximateTiming);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Needs word timing")).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Get word timing" }),
    ).toBeVisible();
  });
});

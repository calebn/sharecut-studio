import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { runPointerCommand } from "../commands/pointer";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { answerQuestions } from "../test/ask";
import {
  modelStatus,
  modelsApi,
  modelsWrapper,
  registryRows,
} from "../test/renderWithModels";
import { UNSUPPORTED_SENTENCE } from "../test/unsupportedStatus";
import { ModelNeedRow, ModelNeedRowView } from "./ModelNeedRow";
import * as stories from "./ModelNeedRow.stories";
import type { DownloadOutcome, ModelState } from "./types";

vi.mock("../commands/pointer", () => ({ runPointerCommand: vi.fn() }));

const WHISPER = {
  id: "whisper",
  variant: "large-v3-turbo",
  label: "Whisper",
  size: "~1.6 GB",
};

function view(over: Partial<Parameters<typeof ModelNeedRowView>[0]> = {}) {
  const onGet = vi.fn();
  const onCancel = vi.fn();
  const result = render(
    <ModelNeedRowView
      placement="need"
      model={WHISPER}
      state={{ kind: "missing" }}
      onGet={onGet}
      onCancel={onCancel}
      {...over}
    />,
  );
  return { onGet, onCancel, ...result };
}

describe("ModelNeedRowView, need placement", () => {
  it("says what is missing and its size, with Get", async () => {
    const { onGet, container } = view();
    expect(screen.getByText("Needs the transcription model")).toBeTruthy();
    expect(screen.getByText("1.6 GB")).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(onGet).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("offers Manage only when given a way to open the Models sheet", async () => {
    const onManage = vi.fn();
    view({ onManage });
    await userEvent.click(
      screen.getByRole("button", { name: "Manage models" }),
    );
    expect(onManage).toHaveBeenCalledOnce();
  });

  it("follows the download in bytes with a Cancel", async () => {
    const { onCancel } = view({
      state: { kind: "downloading", bytes: 420_000_000, total: 1_600_000_000 },
    });
    expect(screen.getByText("420 MB of 1.6 GB")).toBeTruthy();
    const bar = screen.getByRole("progressbar", {
      name: "Getting the transcription model",
    });
    expect(bar.getAttribute("aria-valuenow")).toBe("26");
    await userEvent.click(
      screen.getByRole("button", {
        name: "Cancel the transcription model download",
      }),
    );
    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("draws a visible bar and a visible Cancel word on a downloading sheet row", () => {
    render(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{
          kind: "downloading",
          bytes: 420_000_000,
          total: 1_600_000_000,
        }}
        onGet={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    const bar = screen.getByRole("progressbar", {
      name: "Getting Transcription",
    });
    expect(bar).toHaveClass("sys-status-bar");
    expect(bar).not.toHaveClass("sr-only");
    const fill = bar.querySelector("span") as HTMLElement;
    expect(fill.style.inlineSize).toBe("26.25%");
    const cancel = screen.getByRole("button", {
      name: "Cancel Transcription download",
    });
    expect(cancel).toHaveTextContent("Cancel");
    expect(
      within(cancel).getByText("Cancel", { selector: ":not(.sr-only)" }),
    ).toBeVisible();
  });

  it("labels Cancel on a Waiting sheet row too", () => {
    render(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "queued" }}
        onGet={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Cancel Transcription download" }),
    ).toHaveTextContent("Cancel");
  });

  it("keeps a progressbar and a spoken failure in the sheet row", () => {
    const { rerender } = render(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{
          kind: "downloading",
          bytes: 420_000_000,
          total: 1_600_000_000,
        }}
        onGet={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    const bar = screen.getByRole("progressbar", {
      name: "Getting Transcription",
    });
    expect(bar).toHaveAttribute("aria-valuenow", "26");
    expect(bar).toHaveAttribute("aria-valuetext", "420 MB of 1.6 GB");
    rerender(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "downloading", bytes: 420_000_000, total: null }}
        onGet={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("progressbar", { name: "Getting Transcription" }),
    ).not.toHaveAttribute("aria-valuenow");
    rerender(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{
          kind: "failed",
          failure: { kind: "network", plain: "Couldn't reach the server." },
        }}
        onGet={vi.fn()}
        onCancel={vi.fn()}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Couldn't get Transcription. Couldn't reach the server.",
    );
  });

  it("shows a plain failure with Try again and no raw text", async () => {
    const { onGet } = view({
      state: {
        kind: "failed",
        failure: { kind: "network", plain: "Couldn't reach the server." },
      },
    });
    expect(
      screen.getByText("Couldn't get the transcription model"),
    ).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", {
        name: "Try again to get the transcription model",
      }),
    );
    expect(onGet).toHaveBeenCalledOnce();
  });

  it.each(["need", "list"] as const)(
    "keeps the visible retry label in the %s status action's accessible name",
    async (placement) => {
      const onCheck = vi.fn();
      view({ placement, state: { kind: "unavailable" }, onCheck });
      const retry = screen.getByRole("button", {
        name: "Try again to check Transcription status",
      });
      expect(retry).toHaveTextContent("Try again");
      await userEvent.click(retry);
      expect(onCheck).toHaveBeenCalledOnce();
    },
  );

  it("explains a blocked Get when another download holds the slot", () => {
    view({ blockedReason: "Another download is running" });
    const get = screen.getByRole("button", {
      name: "Get the transcription model",
    });
    expect(get).toBeGated();
    expect(screen.getByText("Another download is running")).toBeTruthy();
  });

  it("calls an out-of-date model an update", () => {
    view({ state: { kind: "update_needed" } });
    expect(
      screen.getByRole("button", { name: "Update the transcription model" }),
    ).toBeTruthy();
  });
});

describe("ModelNeedRowView, a model this device cannot run", () => {
  const unsupported: ModelState = {
    kind: "unsupported",
    hint: UNSUPPORTED_SENTENCE,
  };

  it("says so in a need row with no Get, Cancel or spinner", async () => {
    const { container } = view({ state: unsupported });
    expect(screen.getByText(UNSUPPORTED_SENTENCE)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("says so in a list row with no Get, Cancel or Try again", async () => {
    const { container } = view({
      placement: "list",
      model: { ...WHISPER, size: "~360 MB" },
      state: unsupported,
    });
    expect(screen.getByText("Not available")).toBeTruthy();
    expect(screen.getByText("Transcription")).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("shows a model-specific recovery hint without offering a download", async () => {
    const hint =
      "To use the verified model, unset PODCAST_MCP_WORD_ALIGNER_MODEL.";
    const { container } = view({
      placement: "list",
      state: { kind: "unsupported", hint },
    });
    expect(screen.getByText(hint)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
    await expectNoA11yViolations(container);
  });
});

describe("ModelNeedRowView, a model only this model cannot run", () => {
  it("shows the server's own sentence under the row when it is not the audio one", () => {
    const sentence =
      "ShareCut can't time words or tell speakers apart on this device yet.";
    view({
      placement: "list",
      model: { ...WHISPER, size: "~360 MB" },
      state: { kind: "unsupported", hint: sentence },
    });
    expect(screen.getByText("Not available")).toBeTruthy();
    expect(screen.getByText(sentence)).toBeTruthy();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("does not repeat the audio sentence the sheet already says once", () => {
    view({
      placement: "list",
      model: { ...WHISPER, size: "~360 MB" },
      state: { kind: "unsupported", hint: UNSUPPORTED_SENTENCE },
    });
    expect(screen.queryByText(UNSUPPORTED_SENTENCE)).toBeNull();
  });
});

describe("ModelNeedRowView, list placement", () => {
  const meta = (state: ModelState) => {
    const { unmount } = view({
      placement: "list",
      model: { ...WHISPER, size: "~360 MB" },
      state,
    });
    const text = document.querySelector(".sys-need-meta")?.textContent;
    unmount();
    return text;
  };

  it("writes size and state in the meta line", () => {
    expect(meta({ kind: "missing" })).toBe("Not installed · 360 MB");
    expect(meta({ kind: "installed" })).toBe("Installed · 360 MB");
    expect(meta({ kind: "update_needed" })).toBe("Update available · 360 MB");
  });

  it("names the capability by what it does", () => {
    view({ placement: "list" });
    expect(screen.getByText("Transcription")).toBeTruthy();
  });

  it("has Get when missing, a ring with cancel while it runs, and nothing once installed", async () => {
    const { onGet, onCancel, rerender } = view({ placement: "list" });
    await userEvent.click(
      screen.getByRole("button", { name: "Get Transcription" }),
    );
    expect(onGet).toHaveBeenCalledOnce();
    rerender(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "downloading", bytes: 1, total: 4 }}
        onGet={onGet}
        onCancel={onCancel}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel Transcription download" }),
    );
    expect(onCancel).toHaveBeenCalledOnce();
    rerender(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "installed" }}
        onGet={onGet}
        onCancel={onCancel}
      />,
    );
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("keeps focus inside the row when Get gives way to Cancel", async () => {
    const onGet = vi.fn();
    const onCancel = vi.fn();
    const { rerender } = render(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "missing" }}
        onGet={onGet}
        onCancel={onCancel}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Get Transcription" }),
    );
    rerender(
      <ModelNeedRowView
        placement="list"
        model={WHISPER}
        state={{ kind: "downloading", bytes: 1, total: 4 }}
        onGet={onGet}
        onCancel={onCancel}
      />,
    );
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Cancel Transcription download" }),
    );
  });
});

describe("ModelNeedRowView, Remove in the sheet row", () => {
  const SIZED = { ...WHISPER, id: "word-aligner", label: "Word aligner" };

  it("offers Remove in a more menu for an installed model and for one that needs an update", async () => {
    const onRemove = vi.fn();
    const onGet = vi.fn();
    const { rerender } = render(
      <ModelNeedRowView
        placement="list"
        model={SIZED}
        state={{ kind: "installed" }}
        onGet={onGet}
        onCancel={vi.fn()}
        onRemove={onRemove}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "More for Word timing" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove Word timing" }),
    );
    expect(onRemove).toHaveBeenCalledOnce();
    rerender(
      <ModelNeedRowView
        placement="list"
        model={SIZED}
        state={{ kind: "update_needed" }}
        onGet={onGet}
        onCancel={vi.fn()}
        onRemove={onRemove}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Update Word timing" }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "More for Word timing" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Update Word timing" }),
    );
    expect(onGet).toHaveBeenCalledOnce();
    expect(
      screen.getByRole("button", { name: "More for Word timing" }),
    ).toBeVisible();
    rerender(
      <ModelNeedRowView
        placement="list"
        model={SIZED}
        state={{ kind: "missing" }}
        onGet={onGet}
        onCancel={vi.fn()}
        onRemove={onRemove}
      />,
    );
    expect(screen.queryByRole("button", { name: /^More for/ })).toBeNull();
  });
});

describe("ModelNeedRow with a models provider", () => {
  function mount(
    model: Parameters<typeof ModelNeedRow>[0]["model"],
    rows = registryRows(),
    placement: "need" | "list" = "need",
    variant = "large-v3-turbo",
  ) {
    const api = modelsApi({
      status: modelStatus(rows, { whisper_model: variant }),
    });
    const out = render(<ModelNeedRow model={model} placement={placement} />, {
      wrapper: modelsWrapper(api),
    });
    return { api, ...out };
  }

  it("downloads the exact Whisper size the step asked for", async () => {
    const { api } = mount(
      { ...WHISPER, variant: "small.en", size: "~500 MB" },
      registryRows().map((row) =>
        row.id === "whisper"
          ? {
              ...row,
              model: "small.en",
              size: "~500 MB",
              size_bytes: 500_000_000,
            }
          : row,
      ),
      "need",
      "small.en",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(api.download).toHaveBeenCalledWith(["whisper"], {
      whisperModel: "small.en",
    });
  });

  it("opens the Models sheet from Manage for a host, and offers no Manage to a guest", async () => {
    useDawStore.setState({ projectPath: "/tmp/p.json" });
    const { unmount } = mount(WHISPER);
    await userEvent.click(
      screen.getByRole("button", { name: "Manage models" }),
    );
    expect(runPointerCommand).toHaveBeenCalledWith("models.open");
    unmount();
    useDawStore.setState({ projectPath: "share:abc" });
    mount(WHISPER);
    expect(screen.queryByRole("button", { name: "Manage models" })).toBeNull();
    useDawStore.setState({ projectPath: "/tmp/p.json" });
  });

  it("removes an installed model from the sheet row after a confirm", async () => {
    const { asked } = answerQuestions(true);
    const rows = registryRows().map((r) =>
      r.id === "rnnoise" ? { ...r, state: "installed" as const } : r,
    );
    const { api } = mount(
      { id: "rnnoise", variant: null, label: "RNNoise", size: "~0.3 MB" },
      rows,
      "list",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "More for Noise reduction" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove Noise reduction" }),
    );
    await waitFor(() =>
      expect(api.remove).toHaveBeenCalledWith("rnnoise", null),
    );
    expect(asked[0]).toMatchObject({ title: "Remove Noise reduction?" });
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Noise reduction removed.",
      ),
    );
  });

  it("keeps the model when the confirm is declined", async () => {
    answerQuestions(null);
    const rows = registryRows().map((r) =>
      r.id === "rnnoise" ? { ...r, state: "installed" as const } : r,
    );
    const { api } = mount(
      { id: "rnnoise", variant: null, label: "RNNoise", size: "~0.3 MB" },
      rows,
      "list",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "More for Noise reduction" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Remove Noise reduction" }),
    );
    await act(async () => undefined);
    expect(api.remove).not.toHaveBeenCalled();
  });

  it("hands onGet the exact promise from one download", async () => {
    const onGet = vi.fn();
    const outcome = Promise.resolve<DownloadOutcome>({ kind: "ok" });
    const download = vi.fn(() => outcome);
    const api = modelsApi({ status: modelStatus(registryRows()), download });
    render(<ModelNeedRow model={WHISPER} onGet={onGet} />, {
      wrapper: modelsWrapper(api),
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(onGet).toHaveBeenCalledExactlyOnceWith(outcome);
    expect(api.download).toHaveBeenCalledExactlyOnceWith(["whisper"], {
      whisperModel: "large-v3-turbo",
    });
  });

  it("renders nothing once the model is installed", () => {
    const rows = registryRows().map((r) =>
      r.id === "rnnoise" ? { ...r, state: "installed" as const } : r,
    );
    const { container } = mount(
      { id: "rnnoise", variant: null, label: "RNNoise", size: "~0.3 MB" },
      rows,
    );
    expect(container.textContent).toBe("");
  });

  it("blocks Get while a different download holds the slot", () => {
    const { container } = render(<ModelNeedRow model={WHISPER} />, {
      wrapper: modelsWrapper(
        modelsApi({
          status: modelStatus(registryRows()),
          job: {
            id: "j",
            kind: "bootstrap",
            failed_components: [],
            status: "running",
            components: ["rnnoise"],
            whisper_model: "large-v3-turbo",
            download: null,
            error: null,
          },
        }),
      ),
    });
    expect(
      within(container).getByText("Another download is running"),
    ).toBeTruthy();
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

describe("ModelNeedRow stories", () => {
  it("needs story", async () => {
    const { canvasElement, args } = await show(stories.Needs);
    const canvas = within(canvasElement);
    expect(canvas.getByText("Needs the transcription model")).toBeVisible();
    expect(canvas.getByText("1.6 GB")).toBeVisible();
    await storyUser.click(
      canvas.getByRole("button", { name: "Get the transcription model" }),
    );
    expect(args.onGet).toHaveBeenCalledOnce();
  });

  it("downloading story", async () => {
    const { canvasElement } = await show(stories.Downloading);
    const canvas = within(canvasElement);
    expect(canvas.getByText("420 MB of 1.6 GB")).toBeVisible();
    expect(
      canvas.getByRole("button", {
        name: "Cancel the transcription model download",
      }),
    ).toBeVisible();
  });

  it("unsupported story", async () => {
    const { canvasElement } = await show(stories.Unsupported);
    const canvas = within(canvasElement);
    expect(canvas.getByText(UNSUPPORTED_SENTENCE)).toBeVisible();
    expect(canvas.queryByRole("button")).toBeNull();
  });
});

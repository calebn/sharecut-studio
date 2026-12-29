import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { userEvent as storyUser } from "storybook/test";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import type { BootstrapStatus } from "../api";
import * as api from "../api";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { IOS_HOST, IOS_WHISPER_CATALOG } from "../test/iosFixtures";
import {
  modelRow,
  modelStatus,
  modelsApi,
  modelsWrapper,
  registryRows,
} from "../test/renderWithModels";
import { openDialogByLauncher } from "../test/storyDialog";
import {
  UNSUPPORTED_SENTENCE,
  UNSUPPORTED_STATUS,
} from "../test/unsupportedStatus";
import { stubViewportShell } from "../test/viewportShell";
import { ModelsProvider } from "./ModelsProvider";
import { ModelsSheet } from "./ModelsSheet";
import * as stories from "./ModelsSheet.stories";

const tauri = vi.hoisted(() => ({ on: false }));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => tauri.on }));
vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    fetchBootstrapJob: vi.fn().mockResolvedValue(null),
    fetchBootstrapStatus: vi.fn(),
    runBootstrap: vi.fn(),
  };
});

const fetchStatus = vi.mocked(api.fetchBootstrapStatus);

const oldAudioTools = {
  state: "missing",
  source: "unavailable",
  hint: "Private path /tmp/audio-tools/ffmpeg",
  version_problem: {
    kind: "unsupported",
    found: { ffmpeg: "7.1.5", ffprobe: "7.1.5" },
    needed: "9.0.2",
  },
} satisfies BootstrapStatus["tools"]["ffmpeg"];

afterEach(() => {
  fetchStatus.mockReset();
  tauri.on = false;
});

function mount(
  rows = registryRows(),
  over: Parameters<typeof modelsApi>[0] extends infer F
    ? Partial<F>
    : never = {},
  shell: "desktop" | "phone" = "desktop",
) {
  stubViewportShell(shell);
  const api = modelsApi({ status: modelStatus(rows), ...over });
  const onClose = vi.fn();
  const view = render(<ModelsSheet open onClose={onClose} />, {
    wrapper: modelsWrapper(api),
  });
  return { api, onClose, ...view };
}

const names = () =>
  [...document.querySelectorAll(".sys-need-name")].map((el) => el.textContent);

describe("ModelsSheet on a device without audio tools", () => {
  it("says the tools are not there yet and offers no Get, size or retry on any row", async () => {
    tauri.on = true;
    stubViewportShell("desktop");
    const { baseElement } = render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status: UNSUPPORTED_STATUS })),
    });
    expect(await screen.findByText(UNSUPPORTED_SENTENCE)).toBeVisible();
    expect(
      [...document.querySelectorAll(".sys-need-meta")].map(
        (meta) => meta.textContent,
      ),
    ).toEqual(Array(UNSUPPORTED_STATUS.models.length).fill("Not available"));
    expect(
      screen.getByText("Not available", { selector: ".sr-only" }),
    ).toBeTruthy();
    expect(screen.queryByText(/can't transcribe/)).toBeNull();
    expect(
      screen.queryByText("Reinstall ShareCut Studio to restore them."),
    ).toBeNull();
    expect(screen.queryByText(/Download ShareCut Studio again/)).toBeNull();
    expect(screen.queryByRole("group", { name: "Size" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: /^(Get|Try again)/ }),
    ).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    await expectNoA11yViolations(baseElement);
  });
});

describe("ModelsSheet", () => {
  it("does not reuse the previous size's Get while another size is being checked", async () => {
    let finish!: (status: BootstrapStatus) => void;
    fetchStatus
      .mockResolvedValueOnce(modelStatus(registryRows()))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finish = resolve;
          }),
      );
    stubViewportShell("desktop");
    render(
      <ModelsProvider>
        <ModelsSheet open onClose={vi.fn()} />
      </ModelsProvider>,
    );
    expect(
      await screen.findByRole("button", { name: "Get Transcription" }),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /^Balanced/ }));
    expect(
      screen.queryByRole("button", { name: "Get Transcription" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "More for Transcription" }),
    ).toBeNull();
    await act(async () =>
      finish(
        modelStatus(
          registryRows().map((r) =>
            r.id === "whisper" ? modelRow({ ...r, model: "small.en" }) : r,
          ),
          { whisper_model: "small.en" },
        ),
      ),
    );
    expect(
      await screen.findByRole("button", { name: "Get Transcription" }),
    ).toBeVisible();
  });

  it("ignores an installed response for a superseded size", async () => {
    let balanced!: (status: BootstrapStatus) => void;
    let fast!: (status: BootstrapStatus) => void;
    const rows = registryRows().map((r) =>
      r.id === "whisper" ? modelRow({ ...r, state: "installed" }) : r,
    );
    fetchStatus
      .mockResolvedValueOnce(modelStatus(rows))
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            balanced = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            fast = resolve;
          }),
      );
    stubViewportShell("desktop");
    render(
      <ModelsProvider>
        <ModelsSheet open onClose={vi.fn()} />
      </ModelsProvider>,
    );
    await screen.findByRole("button", { name: "More for Transcription" });
    await userEvent.click(screen.getByRole("button", { name: /^Balanced/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Fast/ }));
    await act(async () =>
      balanced(
        modelStatus(
          rows.map((r) =>
            r.id === "whisper" ? modelRow({ ...r, model: "small.en" }) : r,
          ),
          { whisper_model: "small.en" },
        ),
      ),
    );
    expect(screen.getByRole("button", { name: /^Fast/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(
      screen.queryByRole("button", { name: "More for Transcription" }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Get Transcription" }),
    ).toBeNull();
    await act(async () =>
      fast(
        modelStatus(
          rows.map((r) =>
            r.id === "whisper"
              ? modelRow({ ...r, model: "tiny.en", state: "missing" })
              : r,
          ),
          { whisper_model: "tiny.en" },
        ),
      ),
    );
    expect(
      await screen.findByRole("button", { name: "Get Transcription" }),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: /^Fast/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
  });
  it.each(["missing", "installed"] as const)(
    "does not borrow another Whisper size's actions while checking or failed; retries to %s",
    async (state) => {
      let rejectStatus!: (error: Error) => void;
      let resolveRetry!: (status: BootstrapStatus) => void;
      const initial = registryRows().map((r) =>
        r.id === "whisper" ? modelRow({ ...r, state: "installed" }) : r,
      );
      fetchStatus
        .mockResolvedValueOnce(modelStatus(initial))
        .mockImplementationOnce(
          () =>
            new Promise((_, reject) => {
              rejectStatus = reject;
            }),
        )
        .mockImplementationOnce(
          () =>
            new Promise((resolve) => {
              resolveRetry = resolve;
            }),
        );
      vi.mocked(api.runBootstrap).mockClear();
      stubViewportShell("desktop");
      render(
        <ModelsProvider>
          <ModelsSheet open onClose={vi.fn()} />
        </ModelsProvider>,
      );
      expect(
        await screen.findByRole("button", { name: "More for Transcription" }),
      ).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: /^Balanced/ }));
      expect(screen.getByRole("button", { name: /^Balanced/ })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(
        screen.queryByRole("button", { name: "More for Transcription" }),
      ).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Get Transcription" }),
      ).toBeNull();
      expect(screen.getByText("Checking status · 500 MB")).toBeVisible();
      await act(async () =>
        rejectStatus(new Error("Selected status unavailable")),
      );
      expect(
        await screen.findByText("Selected status unavailable"),
      ).toBeVisible();
      expect(screen.getByText("Status unavailable · 500 MB")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "More for Transcription" }),
      ).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Get Transcription" }),
      ).toBeNull();
      await userEvent.click(
        screen.getByRole("button", {
          name: "Try again to check Transcription status",
        }),
      );
      await act(async () =>
        resolveRetry(
          modelStatus(
            initial.map((r) =>
              r.id === "whisper"
                ? modelRow({
                    ...r,
                    model: "small.en",
                    state,
                    size: "~500 MB",
                    size_bytes: 500_000_000,
                  })
                : r,
            ),
            { whisper_model: "small.en" },
          ),
        ),
      );
      expect(
        await screen.findByRole("button", {
          name:
            state === "installed"
              ? "More for Transcription"
              : "Get Transcription",
        }),
      ).toBeVisible();
      expect(screen.getByRole("button", { name: /^Balanced/ })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      expect(api.runBootstrap).not.toHaveBeenCalled();
    },
  );
  it("does not call unknown audio-tool status unavailable while the initial status is loading", async () => {
    let resolveStatus: (status: BootstrapStatus) => void = () => undefined;
    fetchStatus.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveStatus = resolve;
        }),
    );
    tauri.on = true;
    stubViewportShell("desktop");
    render(
      <ModelsProvider>
        <ModelsSheet open onClose={vi.fn()} />
      </ModelsProvider>,
    );

    try {
      expect(screen.getByRole("status")).toHaveTextContent(
        "Checking what is installed",
      );
      expect(screen.queryByText("Audio tools are missing.")).toBeNull();
      expect(
        screen.queryByText("Audio tools need a compatible version."),
      ).toBeNull();
      expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
      expect(
        screen.queryByText(/ShareCut's audio tools are missing/),
      ).toBeNull();
    } finally {
      await act(async () => {
        resolveStatus(
          modelStatus(registryRows(), {
            tools: {
              ffmpeg: {
                state: "missing",
                source: "unavailable",
                hint: null,
                version_problem: null,
              },
            },
          }),
        );
      });
    }

    await waitFor(() =>
      expect(
        screen.getByText("ShareCut's audio tools are missing."),
      ).toBeTruthy(),
    );
    expect(
      screen.getByText(/Download ShareCut Studio again from where you got it/),
    ).toBeTruthy();
    expect(
      screen.queryByRole("link", { name: "Setup guide for the audio tools" }),
    ).toBeNull();
    expect(screen.queryByText("Checking what is installed")).toBeNull();
    expect(names()).toHaveLength(4);
  });

  it("keeps an initial status failure truthful and recovers when status is retried", async () => {
    tauri.on = true;
    fetchStatus
      .mockRejectedValueOnce(new Error("Status request failed"))
      .mockResolvedValueOnce(modelStatus(registryRows()));
    stubViewportShell("desktop");
    render(
      <ModelsProvider>
        <ModelsSheet open onClose={vi.fn()} />
      </ModelsProvider>,
    );
    expect(await screen.findByText("Status request failed")).toBeVisible();
    expect(screen.queryByText("Checking what is installed")).toBeNull();
    expect(screen.queryByText("Audio tools are missing.")).toBeNull();
    expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
    expect(screen.getByText("Couldn't check what is installed")).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Try again to check model status" }),
    );
    expect(await screen.findByText("Transcription")).toBeVisible();
    expect(screen.queryByText("Status request failed")).toBeNull();
    expect(screen.queryByText("Audio tools are missing.")).toBeNull();
    expect(fetchStatus).toHaveBeenCalledTimes(2);
  });

  it("does not warn when the loaded status confirms installed audio tools", () => {
    tauri.on = true;
    mount();
    expect(screen.queryByText("Audio tools are missing.")).toBeNull();
    expect(
      screen.queryByText("ShareCut's audio tools are missing."),
    ).toBeNull();
  });

  it("lists a Model need row per capability, in the order a person meets them, with no Apply", async () => {
    mount();
    const dialog = screen.getByRole("dialog", { name: "Models" });
    expect(names()).toEqual([
      "Transcription",
      "Word timing",
      "Speaker split",
      "Noise reduction",
    ]);
    expect(within(dialog).queryByRole("button", { name: /apply/i })).toBeNull();
    expect(screen.queryByText(/Checking installed models/)).toBeNull();
    await expectNoA11yViolations(document.body);
  });

  it("writes size and state in each row's meta line", () => {
    mount();
    const metas = [...document.querySelectorAll(".sys-need-meta")].map(
      (el) => el.textContent,
    );
    expect(metas).toEqual([
      "Not installed · 1.6 GB",
      "Not installed · 360 MB",
      "Not installed · 83 MB",
      "Not installed · 0.3 MB",
    ]);
  });

  it("gets a model when Get is pressed, and nothing downloads on open", async () => {
    const { api } = mount();
    expect(api.download).not.toHaveBeenCalled();
    await userEvent.click(
      screen.getByRole("button", { name: "Get Noise reduction" }),
    );
    expect(api.download).toHaveBeenCalledWith(["rnnoise"], undefined);
  });

  it("offers Fast, Balanced and Best under Transcription and picks a size without a dialog", async () => {
    const { api } = mount();
    const size = screen.getByRole("group", { name: "Size" });
    const buttons = within(size).getAllByRole("button");
    expect(buttons.map((b) => b.getAttribute("aria-label"))).toEqual([
      null,
      null,
      null,
    ]);
    expect(buttons.map((b) => b.textContent)).toEqual([
      "Fast 75 MB",
      "Balanced 500 MB",
      "Best 1.6 GB",
    ]);
    for (const [name, b] of [
      ["Fast 75 MB", buttons[0]],
      ["Balanced 500 MB", buttons[1]],
      ["Best 1.6 GB", buttons[2]],
    ] as const) {
      expect(within(size).getByRole("button", { name })).toBe(b);
    }
    expect(within(size).getByRole("button", { name: /^Best/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await userEvent.click(
      within(size).getByRole("button", { name: /^Balanced/ }),
    );
    expect(api.whisper.choose).toHaveBeenCalledWith("small.en");
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
  });

  it.each([
    ["tiny.en", "Fast", /English only/],
    ["small.en", "Balanced", /English only/],
    ["large-v3-turbo", "Best", /other languages/i],
  ] as const)(
    "on desktop, %s (%s) shows a note under the Size control that describes it",
    async (model, name, text) => {
      stubViewportShell("desktop");
      const rows = registryRows().map((r) =>
        r.id === "whisper" ? modelRow({ ...r, model }) : r,
      );
      render(<ModelsSheet open onClose={vi.fn()} />, {
        wrapper: modelsWrapper(
          modelsApi({
            status: modelStatus(rows, { whisper_model: model }),
          }),
        ),
      });
      await userEvent.click(
        screen.getByRole("button", { name: new RegExp(`^${name}`) }),
      );
      const note = document.querySelector(".sys-size-note");
      expect(note).not.toBeNull();
      expect(note).toBeVisible();
      expect(note?.textContent).toMatch(text);
      const group = screen.getByRole("group", { name: "Size" });
      const id = group.getAttribute("aria-describedby");
      expect(id).toBeTruthy();
      expect(document.getElementById(id as string)).toBe(note);
      expect(group).toHaveAccessibleDescription(note?.textContent ?? "");
    },
  );

  it("shows every state: installed has no control, a running download has a ring that cancels, a failure retries", async () => {
    const rows = registryRows().map((r) => {
      if (r.id === "whisper") return { ...r, state: "installed" as const };
      if (r.id === "rnnoise") return { ...r, state: "update_needed" as const };
      return r;
    });
    const { api } = mount(rows, {
      failures: {
        "speaker-ecapa/": {
          kind: "network",
          plain: "Couldn't reach the server.",
        },
      },
    });
    const transcription = screen
      .getByText("Transcription")
      .closest(".sys-need")!;
    expect(
      within(transcription as HTMLElement).queryByRole("button", {
        name: /Get|Cancel/,
      }),
    ).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Update Noise reduction" }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "More for Noise reduction" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Update Noise reduction" }),
    );
    expect(api.download).toHaveBeenCalledWith(["rnnoise"], undefined);
    expect(screen.getByText("Couldn't reach the server.")).toBeTruthy();
    await userEvent.click(
      screen.getByRole("button", { name: "Try again Speaker split" }),
    );
    expect(api.download).toHaveBeenCalledWith(["speaker-ecapa"], undefined);
  });

  it("blocks the other Get buttons with the reason while one download runs", async () => {
    mount(registryRows(), {
      job: {
        id: "j1",
        kind: "bootstrap",
        failed_components: [],
        components: ["whisper"],
        whisper_model: "large-v3-turbo",
        status: "running",
        download: {
          component: "whisper",
          bytes: 420_000_000,
          total: 1_600_000_000,
        },
      } as never,
    });
    expect(screen.getByText("420 MB of 1.6 GB")).toBeTruthy();
    expect(
      screen.getByRole("progressbar", { name: "Getting Transcription" }),
    ).toHaveAttribute("aria-valuenow", "26");
    await expectNoA11yViolations(document.body);
    const get = screen.getByRole("button", { name: "Get Noise reduction" });
    expect(get).toBeGated();
    expect(get).toHaveAccessibleDescription("Another download is running");
    const cancel = screen.getByRole("button", {
      name: "Cancel Transcription download",
    });
    expect(cancel).toBeEnabled();
    expect(cancel).toHaveTextContent("Cancel");
    const bars = screen.getAllByRole("progressbar", {
      name: "Getting Transcription",
    });
    expect(bars).toHaveLength(1);
    expect(bars[0]).toHaveClass("sys-status-bar");
    expect(bars[0]).not.toHaveClass("sr-only");
    expect(
      within(screen.getByRole("group", { name: "Size" })).getAllByRole(
        "button",
      )[0],
    ).toBeGated();
  });

  it("shows unified missing-tools copy and the setup guide link in a browser", async () => {
    const status = modelStatus(registryRows());
    status.tools = {
      ffmpeg: {
        state: "missing",
        source: "unavailable",
        hint: null,
        version_problem: null,
      },
    };
    const api = modelsApi({ status });
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(api),
    });
    expect(screen.getByText("Audio tools are missing.")).toBeVisible();
    expect(
      screen.getByText("Reinstall ShareCut Studio to restore them."),
    ).toBeVisible();
    const guide = screen.getByRole("link", {
      name: "Setup guide for the audio tools",
    });
    expect(guide).toBeVisible();
    expect(guide).toHaveAttribute("href", expect.stringContaining("setup.md"));
    expect(guide).toHaveAttribute("target", "_blank");
    expect(guide).toHaveAttribute("rel", "noreferrer");
    await expectNoA11yViolations(document.body);
  });

  it("names the installed and required audio tool versions with the guide link in a narrow browser", async () => {
    mount(
      registryRows(),
      {
        status: modelStatus(registryRows(), {
          tools: { ffmpeg: oldAudioTools },
        }),
      },
      "phone",
    );
    expect(
      screen.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "This computer has FFmpeg 7.1.5 and FFprobe 7.1.5, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Setup guide for the audio tools" }),
    ).toBeVisible();
    expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
    expect(screen.queryByText(/Private path/)).toBeNull();
    await expectNoA11yViolations(document.body);
  });

  it("says plainly to download the app again with no guide link in the desktop app", async () => {
    tauri.on = true;
    const status = modelStatus(registryRows());
    status.tools = { ffmpeg: oldAudioTools };
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status })),
    });
    expect(
      screen.getByText("ShareCut's audio tools are missing."),
    ).toBeVisible();
    expect(
      screen.getByText(/Download ShareCut Studio again from where you got it/),
    ).toBeVisible();
    expect(screen.queryByText("Audio tools are missing.")).toBeNull();
    expect(
      screen.queryByText("Audio tools need a compatible version."),
    ).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
    expect(screen.queryByText(/This computer has FFmpeg/)).toBeNull();
    await expectNoA11yViolations(document.body);
  });

  it("offers Check again on the desktop row and refreshes the status", async () => {
    tauri.on = true;
    const status = modelStatus(registryRows());
    status.tools = {
      ffmpeg: {
        state: "missing",
        source: "unavailable",
        hint: null,
        version_problem: null,
      },
    };
    const models = modelsApi({ status });
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(models),
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Check again for the audio tools" }),
    );
    expect(models.refresh).toHaveBeenCalled();
  });

  it("names the incompatible app build versions with no guide link in an iPhone shell", async () => {
    tauri.on = true;
    const status = modelStatus(registryRows(), {
      host: IOS_HOST,
      whisper_model: "small.en-q5_1",
      whisper_models: IOS_WHISPER_CATALOG,
      tools: { ffmpeg: oldAudioTools },
    });
    const { unmount } = render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status })),
    });
    expect(
      screen.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "This app build has FFmpeg 7.1.5 and FFprobe 7.1.5, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/computer/)).toBeNull();
    expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
    expect(screen.queryByText(/Download ShareCut Studio again/)).toBeNull();
    await expectNoA11yViolations(document.body);
    unmount();

    const inProcessStatus = modelStatus(registryRows(), {
      host: IOS_HOST,
      whisper_model: "small.en-q5_1",
      whisper_models: IOS_WHISPER_CATALOG,
      tools: {
        ffmpeg: {
          state: "missing",
          source: "in_process",
          hint: "unsupported build",
          version_problem: {
            kind: "unsupported",
            found: { ffmpeg: "8.1.0", ffprobe: null },
            needed: "9.0.2",
          },
        },
      },
    });
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status: inProcessStatus })),
    });
    expect(
      screen.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "This app build has FFmpeg 8.1.0, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/computer/)).toBeNull();
    expect(screen.queryByText(/Reinstall ShareCut Studio/)).toBeNull();
  });

  it("keeps the missing title, reinstall line, and no link in an iPhone shell when there is no version problem", () => {
    tauri.on = true;
    const status = modelStatus(registryRows(), {
      host: IOS_HOST,
      whisper_model: "small.en-q5_1",
      whisper_models: IOS_WHISPER_CATALOG,
      tools: {
        ffmpeg: {
          state: "missing",
          source: "in_process",
          hint: "not linked",
          version_problem: null,
        },
      },
    });
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status })),
    });
    expect(screen.getByText("Audio tools are missing.")).toBeVisible();
    expect(
      screen.getByText("Reinstall ShareCut Studio to restore them."),
    ).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(/Download ShareCut Studio again/)).toBeNull();
  });

  it("is the full-height bottom sheet on a phone", () => {
    mount(registryRows(), {}, "phone");
    expect(document.querySelector(".bottom-sheet")).not.toBeNull();
    expect(names()).toHaveLength(4);
  });

  it("is a modal side sheet docked to the end edge on a desktop, not a centered card", () => {
    mount();
    const root = document.querySelector(".ui-dialog-root");
    expect(root).toHaveClass("ui-dialog-root--end");
    expect(screen.getByRole("dialog", { name: "Models" })).toBeVisible();
    expect(
      document.querySelector(".sys-sheet-end.models-sheet"),
    ).not.toBeNull();
    expect(document.querySelector(".sys-sheet-centered")).toBeNull();
    expect(document.querySelector(".bottom-sheet")).toBeNull();
  });

  it("closes from its Close button", async () => {
    const { onClose } = mount();
    await userEvent.click(screen.getByRole("button", { name: /^Close$/ }));
    expect(onClose).toHaveBeenCalled();
  });

  it("lists only the models the server reports", () => {
    mount([modelRow({ id: "whisper", label: "Whisper" })]);
    expect(names()).toEqual(["Transcription"]);
  });
});

describe("ModelsSheet on an iPhone", () => {
  beforeEach(() => stubViewportShell("phone"));
  const phoneRows = () => [
    modelRow({
      id: "whisper",
      label: "Whisper",
      tier: "required",
      model: "small.en-q5_1",
      size: "190 MB",
      size_bytes: 190_000_000,
    }),
  ];
  const phoneStatus = () =>
    modelStatus(phoneRows(), {
      host: IOS_HOST,
      whisper_model: "small.en-q5_1",
      whisper_models: IOS_WHISPER_CATALOG,
    });

  it("offers the iPhone's Recommended and Less accurate sizes with the description", async () => {
    const phone = modelsApi({ status: phoneStatus() });
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(phone),
    });
    const recommended = screen.getByRole("button", {
      name: "Recommended 190 MB",
    });
    expect(recommended).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("button", { name: "Less accurate 60 MB" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(screen.queryByRole("button", { name: /^Fast/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /^Best/ })).toBeNull();
    expect(
      screen.getByText(first(IOS_WHISPER_CATALOG).description),
    ).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Less accurate 60 MB" }),
    );
    expect(phone.whisper.choose).toHaveBeenCalledWith("base.en-q5_1");
  });

  it("describes the size group by the description note", () => {
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(modelsApi({ status: phoneStatus() })),
    });
    expect(
      screen.getByRole("group", { name: "Size" }),
    ).toHaveAccessibleDescription(first(IOS_WHISPER_CATALOG).description);
  });

  it("shows the description of the chosen size only", () => {
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(
        modelsApi({
          status: { ...phoneStatus(), whisper_model: "base.en-q5_1" },
        }),
      ),
    });
    expect(
      screen.getByText(at(IOS_WHISPER_CATALOG, 1).description),
    ).toBeVisible();
    expect(
      screen.queryByText(first(IOS_WHISPER_CATALOG).description),
    ).toBeNull();
  });

  it("names a download of the other size by its label, not its id", () => {
    const phone = modelsApi({ status: phoneStatus() });
    phone.downloads = [
      {
        id: "whisper",
        label: "Whisper",
        purpose: "transcription",
        tier: "required",
        size: "60 MB",
        sizeBytes: 60_000_000,
        variant: "base.en-q5_1",
        state: { kind: "downloading", bytes: 10_000_000, total: 60_000_000 },
      },
    ];
    render(<ModelsSheet open onClose={vi.fn()} />, {
      wrapper: modelsWrapper(phone),
    });
    expect(
      screen.getByRole("group", { name: "Transcription, Less accurate" }),
    ).toBeVisible();
  });
});

setProjectAnnotations(preview);

const openSheet = (canvasElement: HTMLElement) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open models",
    dialogName: "Models",
  });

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

describe("ModelsSheet stories", () => {
  it("fresh install story", async () => {
    const { canvasElement } = await show(stories.FreshInstall);
    const sheet = await openSheet(canvasElement);
    expect(
      within(sheet).getAllByRole("button", { name: /^Get / }),
    ).toHaveLength(4);
    expect(
      within(sheet).getByRole("button", { name: /^Best/ }),
    ).toHaveAttribute("aria-pressed", "true");
    await storyUser.click(
      within(sheet).getByRole("button", { name: /^Balanced/ }),
    );
  });

  it("i phone transcription story", async () => {
    const { canvasElement } = await show(stories.IPhoneTranscription);
    const sheet = await openSheet(canvasElement);
    expect(
      within(sheet).getByRole("button", { name: "Recommended 190 MB" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(sheet).getByRole("button", { name: "Less accurate 60 MB" }),
    ).toBeVisible();
    expect(within(sheet).queryByRole("button", { name: /^Best/ })).toBeNull();
    const firstCatalog = IOS_WHISPER_CATALOG[0];
    if (!firstCatalog) throw new Error("Expected iOS Whisper catalog entry");
    expect(within(sheet).getByText(firstCatalog.description)).toBeVisible();
  });

  it("unsupported device story", async () => {
    const { canvasElement } = await show(stories.UnsupportedDevice);
    const sheet = await openSheet(canvasElement);
    expect(
      within(sheet).getByText(
        "ShareCut can't process audio on this device yet.",
      ),
    ).toBeVisible();
    expect(within(sheet).queryByRole("button", { name: /^Get / })).toBeNull();
    expect(within(sheet).queryByRole("group", { name: "Size" })).toBeNull();
  });

  it("mixed story", async () => {
    const { canvasElement } = await show(stories.Mixed);
    const sheet = await openSheet(canvasElement);
    expect(
      within(sheet).queryByRole("button", { name: "Update Noise reduction" }),
    ).toBeNull();
    await storyUser.click(
      within(sheet).getByRole("button", { name: "More for Noise reduction" }),
    );
    expect(
      within(canvasElement.ownerDocument.body).getByRole("menuitem", {
        name: "Update Noise reduction",
      }),
    ).toBeEnabled();
    await storyUser.keyboard("{Escape}");
    expect(
      within(sheet).getByRole("button", { name: "Try again Speaker split" }),
    ).toBeEnabled();
  });

  it("downloading story", async () => {
    const { canvasElement } = await show(stories.Downloading);
    const sheet = await openSheet(canvasElement);
    expect(within(sheet).getByText("420 MB of 1.6 GB")).toBeVisible();
    expect(
      within(sheet).getByRole("button", { name: "Get Noise reduction" }),
    ).toBeGated();
  });

  it("failed story", async () => {
    const { canvasElement } = await show(stories.Failed);
    const sheet = await openSheet(canvasElement);
    expect(
      within(sheet).getByRole("button", { name: "Try again Transcription" }),
    ).toBeEnabled();
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const sheet = await openSheet(canvasElement);
    expect(within(sheet).getByText("Installed · 1.6 GB")).toBeVisible();
  });
});

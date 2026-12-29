import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VersionProblem } from "../../api";
import { expectNoA11yViolations } from "../../test/a11y";
import { SetupCard } from "./SetupCard";

const noop = () => {};

describe("SetupCard needed", () => {
  it("makes Get ready the neutral button, not the filled one", () => {
    render(
      <SetupCard
        state="needed"
        sizeLabel="about 2 GB"
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    const button = screen.getByRole("button", { name: "Get ready" });
    expect(button).not.toHaveClass("primary");
    expect(button).toHaveClass("modifier-action");
  });
});

describe("SetupCard needed on an iPhone", () => {
  const card = (onPhone: boolean) => (
    <SetupCard
      state="needed"
      sizeLabel="about 190 MB"
      onPhone={onPhone}
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
    />
  );
  it("says transcription runs on the iPhone, not on a computer", () => {
    render(card(true));
    expect(
      screen.getByText(
        "Transcription runs on this iPhone. One download, about 190 MB.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/computer/)).toBeNull();
  });
  it("keeps the computer sentence off a phone", () => {
    render(card(false));
    expect(
      screen.getByText(
        "Transcription and cut-finding run on this computer. One download, about 190 MB.",
      ),
    ).toBeVisible();
  });
});

describe("SetupCard with the audio tools missing", () => {
  const card = (over: {
    desktop?: boolean;
    onPhone?: boolean;
    versionProblem?: VersionProblem;
  }) => (
    <SetupCard
      state="tools-missing"
      sizeLabel=""
      {...over}
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
    />
  );
  const GUIDE = { name: "Setup guide for the audio tools" };
  const REINSTALL = "Reinstall ShareCut Studio to restore them.";

  it("keeps the setup guide link in a browser or source install", () => {
    render(card({}));
    expect(screen.getByText("Audio tools are missing.")).toBeVisible();
    expect(screen.getByText(REINSTALL)).toBeVisible();
    expect(screen.getByRole("link", GUIDE)).toHaveAttribute(
      "href",
      expect.stringContaining("setup.md"),
    );
    expect(screen.getByRole("button", { name: "Check again" })).toBeVisible();
  });

  it("says to download the app again in plain words and links nothing on a desktop", () => {
    render(card({ desktop: true }));
    expect(
      screen.getByText("ShareCut's audio tools are missing."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "Download ShareCut Studio again from where you got it, replace this copy, then reopen it. Your episodes are not affected.",
      ),
    ).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByText(REINSTALL)).toBeNull();
    expect(screen.getByRole("button", { name: "Check again" })).toBeVisible();
  });

  it("says reinstall with no link on an iPhone, app or browser", () => {
    render(card({ onPhone: true }));
    expect(screen.getByText("Audio tools are missing.")).toBeVisible();
    expect(screen.getByText(REINSTALL)).toBeVisible();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByRole("button", { name: "Check again" })).toBeVisible();
  });
});

describe("SetupCard with the audio tools at the wrong version", () => {
  const card = (over: {
    desktop?: boolean;
    onPhone?: boolean;
    versionProblem: VersionProblem;
  }) => (
    <SetupCard
      state="tools-missing"
      sizeLabel=""
      {...over}
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
    />
  );
  const REINSTALL = "Reinstall ShareCut Studio to restore them.";
  const needed = "9.0.2";

  it.each([
    [
      "ffmpeg",
      { ffmpeg: "8.0.1", ffprobe: null },
      "This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
    ],
    [
      "ffprobe",
      { ffmpeg: null, ffprobe: "8.0.1" },
      "This computer has FFprobe 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
    ],
    [
      "both",
      { ffmpeg: "8.0.1", ffprobe: "7.1.0" },
      "This computer has FFmpeg 8.0.1 and FFprobe 7.1.0, but ShareCut needs 9.0.2 or a later 9.x.",
    ],
  ])(
    "names the %s version in a browser and keeps the guide link",
    (_n, found, sentence) => {
      render(card({ versionProblem: { kind: "unsupported", found, needed } }));
      expect(
        screen.getByText("Audio tools need a compatible version."),
      ).toBeVisible();
      expect(screen.queryByText("Audio tools are missing.")).toBeNull();
      expect(screen.getByText(sentence)).toBeVisible();
      expect(screen.queryByText(REINSTALL)).toBeNull();
      expect(
        screen.getByRole("link", { name: "Setup guide for the audio tools" }),
      ).toBeVisible();
    },
  );

  it("says the two releases do not match", () => {
    render(
      card({
        versionProblem: {
          kind: "mismatch",
          found: { ffmpeg: "9.0.2", ffprobe: "9.1.0" },
          needed,
        },
      }),
    );
    expect(
      screen.getByText(
        "FFmpeg 9.0.2 and FFprobe 9.1.0 don't match. ShareCut needs a matching pair, 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    expect(
      screen.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
  });

  it("leaves the desktop copy alone", () => {
    const versionProblem: VersionProblem = {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed,
    };
    render(card({ desktop: true, versionProblem }));
    expect(
      screen.getByText("ShareCut's audio tools are missing."),
    ).toBeVisible();
    expect(screen.getByText(/Download ShareCut Studio again/)).toBeVisible();
    expect(screen.queryByText(/FFmpeg 8\.0\.1/)).toBeNull();
  });

  it("names the app build versions on an iPhone with no computer wording or guide link", () => {
    const versionProblem: VersionProblem = {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed,
    };
    render(card({ onPhone: true, versionProblem }));
    expect(
      screen.getByText("Audio tools need a compatible version."),
    ).toBeVisible();
    expect(
      screen.getByText(
        "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/computer/)).toBeNull();
    expect(screen.queryByText(/Reinstall/)).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.getByRole("button", { name: "Check again" })).toBeVisible();
  });

  it("announces the compatible-version heading when checking lands on tools-missing with a versionProblem", () => {
    const versionProblem: VersionProblem = {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed,
    };
    const { rerender } = render(
      <SetupCard
        state="checking"
        sizeLabel=""
        onPhone
        versionProblem={versionProblem}
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    rerender(card({ onPhone: true, versionProblem }));
    expect(screen.getByRole("status")).toHaveTextContent(
      "Audio tools need a compatible version.",
    );

    const { rerender: rerenderPlain } = render(
      <SetupCard
        state="checking"
        sizeLabel=""
        onPhone
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    rerenderPlain(
      <SetupCard
        state="tools-missing"
        sizeLabel=""
        onPhone
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    expect(screen.getAllByRole("status")[1]).toHaveTextContent(
      "Audio tools are missing.",
    );
  });
});

describe("SetupCard on a device without audio tools", () => {
  it("shows the server's sentence and offers nothing to do", async () => {
    const { container } = render(
      <SetupCard
        state="tools-unsupported"
        sizeLabel=""
        detail="ShareCut can't process audio on this device yet."
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    expect(screen.getByRole("heading", { name: "Audio tools" })).toBeVisible();
    expect(
      screen.getByText("ShareCut can't process audio on this device yet."),
    ).toBeVisible();
    expect(screen.queryByRole("button")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    expect(screen.queryByRole("progressbar")).toBeNull();
    await expectNoA11yViolations(container);
  });
});

describe("SetupCard after a failed download", () => {
  const failedCard = (
    props: Partial<React.ComponentProps<typeof SetupCard>> = {},
  ) => (
    <SetupCard
      state="failed"
      sizeLabel="about 2 GB"
      detail="The download server doesn't have the speech model."
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
      {...props}
    />
  );

  it("says why and offers Try again and Choose…", async () => {
    const onRetry = vi.fn();
    const onChoose = vi.fn();
    const { container } = render(failedCard({ onRetry, onChoose }));
    expect(screen.getByText("The download didn't finish.")).toBeVisible();
    expect(
      screen.getByText("The download server doesn't have the speech model."),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    await userEvent.click(screen.getByRole("button", { name: "Choose…" }));
    expect(onRetry).toHaveBeenCalledOnce();
    expect(onChoose).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("falls back to Get ready when a size change in the sheet clears the failure", () => {
    const { rerender } = render(failedCard());
    rerender(failedCard({ state: "needed", detail: undefined }));
    expect(screen.getByRole("button", { name: "Get ready" })).toBeVisible();
    expect(screen.queryByText("The download didn't finish.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Choose…" })).not.toBeNull();
  });

  it("moves focus to Try again when a cancel lands on a failed card", async () => {
    function Harness() {
      const [state, setState] = useState<"downloading" | "failed">(
        "downloading",
      );
      return (
        <SetupCard
          state={state}
          sizeLabel="about 2 GB"
          detail="The download server doesn't have the speech model."
          onGetReady={noop}
          onChoose={noop}
          onCancel={() => setState("failed")}
          onRetry={noop}
          onNotNow={noop}
        />
      );
    }
    render(<Harness />);
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel the download" }),
    );
    expect(screen.getByRole("button", { name: "Try again" })).toHaveFocus();
  });
});

describe("SetupCard checking", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("announces the wait politely, and only after the 300 ms blank", () => {
    render(
      <SetupCard
        state="checking"
        sizeLabel=""
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={noop}
        onNotNow={noop}
      />,
    );
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
    act(() => {
      vi.advanceTimersByTime(300);
    });
    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Reading the setup status");
    expect(status.closest('[aria-busy="true"]')).toBeNull();
  });

  it("gives up after 8 s and offers Try again", () => {
    const onRetry = vi.fn();
    render(
      <SetupCard
        state="checking"
        sizeLabel=""
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={onRetry}
        onNotNow={noop}
      />,
    );
    act(() => {
      vi.advanceTimersByTime(8000);
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "Couldn't check what's installed.",
    );
    expect(
      within(
        screen.getByRole("region", { name: "Get ShareCut ready" }),
      ).getByText("Couldn't check what's installed."),
    ).toBeVisible();
    screen.getByRole("button", { name: "Try again" }).click();
    expect(onRetry).toHaveBeenCalledOnce();
  });
});

describe("SetupCard cancel", () => {
  function Harness() {
    const [state, setState] = useState<"downloading" | "needed">("downloading");
    return (
      <SetupCard
        state={state}
        sizeLabel="about 2 GB"
        onGetReady={noop}
        onChoose={noop}
        onCancel={() => setState("needed")}
        onRetry={noop}
        onNotNow={noop}
      />
    );
  }

  it("moves focus to Get ready when the cancelled row re-renders", async () => {
    render(<Harness />);
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel the download" }),
    );
    expect(screen.getByRole("button", { name: "Get ready" })).toHaveFocus();
  });

  it("falls back to the card heading when no button is offered", async () => {
    function ToolsHarness() {
      const [state, setState] = useState<"downloading" | "tools-missing">(
        "downloading",
      );
      return (
        <SetupCard
          state={state}
          sizeLabel=""
          onGetReady={noop}
          onChoose={noop}
          onCancel={() => setState("tools-missing")}
          onRetry={noop}
          onNotNow={noop}
        />
      );
    }
    render(<ToolsHarness />);
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel the download" }),
    );
    expect(
      screen.getByRole("heading", { name: "Get ShareCut ready" }),
    ).toHaveFocus();
  });
});

it("returns focus to Get ready when Check again finds the audio tools", async () => {
  function Harness() {
    const [state, setState] = useState<"tools-missing" | "needed">(
      "tools-missing",
    );
    return (
      <SetupCard
        state={state}
        sizeLabel="about 2 GB"
        onGetReady={noop}
        onChoose={noop}
        onCancel={noop}
        onRetry={() => setState("needed")}
        onNotNow={noop}
      />
    );
  }

  render(<Harness />);
  const user = userEvent.setup();
  screen.getByRole("button", { name: "Check again" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.getByRole("button", { name: "Get ready" })).toHaveFocus();
});

it.each([false, true])(
  "recovers Check again after a missing-tools retry unless focus moved (%s)",
  async (moveFocus) => {
    const card = (state: "tools-missing" | "checking") => (
      <>
        <button type="button">Other action</button>
        <SetupCard
          state={state}
          sizeLabel="about 2 GB"
          onGetReady={noop}
          onChoose={noop}
          onCancel={noop}
          onRetry={noop}
          onNotNow={noop}
        />
      </>
    );

    const { rerender } = render(card("tools-missing"));
    const user = userEvent.setup();
    const retry = screen.getByRole("button", { name: "Check again" });
    retry.focus();
    await user.keyboard("{Enter}");
    const other = screen.getByRole("button", { name: "Other action" });
    if (moveFocus) other.focus();
    rerender(card("checking"));
    rerender(card("tools-missing"));
    expect(
      moveFocus ? other : screen.getByRole("button", { name: "Check again" }),
    ).toHaveFocus();
  },
);

describe("SetupCard downloading", () => {
  const card = (progress?: number) => (
    <SetupCard
      state="downloading"
      progress={progress}
      detail="1.1 GB of 2.0 GB · about 3 min"
      sizeLabel="about 2 GB"
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
    />
  );

  it("shows the percent while the bar keeps one name", () => {
    render(card(0.55));
    expect(screen.getByText("Downloading 55%")).toBeVisible();
    expect(
      screen.getByRole("progressbar", { name: "Downloading" }),
    ).toHaveAttribute("aria-valuenow", "55");
  });

  it("names no percent while the total is unknown", () => {
    render(card());
    expect(screen.getByText("Downloading")).toBeVisible();
    expect(screen.queryByText(/%/)).toBeNull();
  });
});

describe("SetupCard actions", () => {
  const card = (over: Partial<React.ComponentProps<typeof SetupCard>>) => (
    <SetupCard
      state="needed"
      sizeLabel="about 2 GB"
      onGetReady={noop}
      onChoose={noop}
      onCancel={noop}
      onRetry={noop}
      onNotNow={noop}
      {...over}
    />
  );

  it("reports Get ready, Choose… and Not now from the more menu", async () => {
    const user = userEvent.setup();
    const onGetReady = vi.fn();
    const onChoose = vi.fn();
    const onNotNow = vi.fn();
    render(card({ onGetReady, onChoose, onNotNow }));
    await user.click(screen.getByRole("button", { name: "Get ready" }));
    expect(onGetReady).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: "Choose…" }));
    expect(onChoose).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: "More about setup" }));
    await user.click(screen.getByRole("menuitem", { name: "Not now" }));
    expect(onNotNow).toHaveBeenCalledOnce();
    await waitFor(() => expect(screen.queryByRole("menu")).toBeNull());
  });

  it("reports a cancelled download", async () => {
    const onCancel = vi.fn();
    render(card({ state: "downloading", progress: 0.55, onCancel }));
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel the download" }),
    );
    expect(onCancel).toHaveBeenCalledOnce();
  });

  it("draws neither the title nor a Checking box while checking", () => {
    render(card({ state: "checking", sizeLabel: "" }));
    expect(screen.queryByText("Get ShareCut ready")).toBeNull();
    expect(screen.queryByText(/Checking/)).toBeNull();
  });

  it.each([false, true])(
    "offers Check again, not Get ready, with the tools missing (desktop %s)",
    async (desktop) => {
      const onRetry = vi.fn();
      render(card({ state: "tools-missing", sizeLabel: "", desktop, onRetry }));
      expect(screen.queryByRole("button", { name: "Get ready" })).toBeNull();
      await userEvent.click(
        screen.getByRole("button", { name: "Check again" }),
      );
      expect(onRetry).toHaveBeenCalledOnce();
    },
  );

  it.each([
    undefined,
    {
      kind: "unsupported",
      found: { ffmpeg: "8.0.1", ffprobe: null },
      needed: "9.0.2",
    } as const,
  ])("links the setup guide as a text button (%#)", (versionProblem) => {
    render(card({ state: "tools-missing", sizeLabel: "", versionProblem }));
    const guide = screen.getByRole("link", {
      name: "Setup guide for the audio tools",
    });
    expect(guide).toHaveAttribute("href", expect.stringContaining("setup.md"));
    expect(guide).toHaveClass("sys-text-btn");
  });
});

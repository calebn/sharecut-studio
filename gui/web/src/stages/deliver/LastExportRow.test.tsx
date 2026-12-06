import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import type { DeliverFiles } from "./deliverFiles";
import { RUNNING_REASON } from "./exportedFileModel";
import { LastExportRow } from "./LastExportRow";

const NOW = Date.parse("2026-06-01T14:00:00Z");
const EXPORTED_AT = "2026-06-01T12:00:00Z";

const CURRENT_AUDIO = {
  id: "ep.mp3",
  name: "ep.mp3",
  kind: "audio" as const,
  label: "Listening file",
  bytes: 5_000_000,
  current: true,
  href: "/api/export/files/ep.mp3",
};

const STALE_AUDIO = {
  ...CURRENT_AUDIO,
  current: false,
};

const ARCHIVE = {
  name: "ep-export.zip",
  count: 2,
  bytes: 10_000_000,
  href: "/api/export/archive",
};

afterEach(() => {
  vi.useRealTimers();
});

describe("LastExportRow", () => {
  it("renders nothing when lastExportedAt is absent", () => {
    const { container } = render(
      <LastExportRow
        files={{
          files: [CURRENT_AUDIO],
          archive: null,
          access: "reveal",
          lastExportedAt: null,
        }}
        nowMs={NOW}
      />,
    );
    expect(container.firstChild).toBeNull();
  });

  it("renders desktop Reveal and calls onReveal without a11y violations", async () => {
    const onReveal = vi.fn();
    const files: DeliverFiles = {
      files: [CURRENT_AUDIO],
      archive: null,
      access: "reveal",
      lastExportedAt: EXPORTED_AT,
      onReveal,
    };
    const { container } = render(<LastExportRow files={files} nowMs={NOW} />);
    expect(
      screen.getByRole("heading", { name: "Last export" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Last export 2 h ago")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Reveal last export, ep.mp3" }),
    );
    expect(onReveal).toHaveBeenCalledWith(CURRENT_AUDIO);
    await expectNoA11yViolations(container);
  });

  it("renders browser Download all link and calls onStarted without a11y violations", async () => {
    const onStarted = vi.fn();
    const files: DeliverFiles = {
      files: [CURRENT_AUDIO],
      archive: ARCHIVE,
      access: "download",
      lastExportedAt: EXPORTED_AT,
      onStarted,
    };
    const { container } = render(<LastExportRow files={files} nowMs={NOW} />);
    const link = screen.getByRole("link", {
      name: /^Last export: Download all 2 files/,
    });
    expect(link).toHaveAttribute("href", ARCHIVE.href);
    expect(link).toHaveAttribute("download", ARCHIVE.name);
    link.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(link);
    expect(onStarted).toHaveBeenCalledOnce();
    await expectNoA11yViolations(container);
  });

  it("renders stale browser Download link and calls onStarted", async () => {
    const onStarted = vi.fn();
    const files: DeliverFiles = {
      files: [STALE_AUDIO],
      archive: null,
      access: "download",
      lastExportedAt: EXPORTED_AT,
      onStarted,
    };
    render(<LastExportRow files={files} nowMs={NOW} />);
    expect(screen.getByText("Edited since export")).toBeInTheDocument();
    const link = screen.getByRole("link", {
      name: "Download last export, ep.mp3",
    });
    expect(link).toHaveAttribute("href", STALE_AUDIO.href);
    expect(link).toHaveAttribute("download", STALE_AUDIO.name);
    link.addEventListener("click", (event) => event.preventDefault());
    await userEvent.click(link);
    expect(onStarted).toHaveBeenCalledOnce();
  });

  it("disables the action with RUNNING_REASON while exporting", () => {
    const files: DeliverFiles = {
      files: [CURRENT_AUDIO],
      archive: ARCHIVE,
      access: "download",
      lastExportedAt: EXPORTED_AT,
      exporting: true,
    };
    render(<LastExportRow files={files} nowMs={NOW} />);
    const button = screen.getByRole("button", {
      name: /^Last export: Download all 2 files/,
    });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription(RUNNING_REASON);
    expect(screen.getByText(RUNNING_REASON)).toBeInTheDocument();
  });

  it("refreshes the relative age every 60 seconds when wall clock is used", () => {
    vi.useFakeTimers();
    vi.setSystemTime(NOW);
    const files: DeliverFiles = {
      files: [CURRENT_AUDIO],
      archive: null,
      access: "reveal",
      lastExportedAt: "2026-06-01T13:59:30Z",
    };
    render(<LastExportRow files={files} />);
    expect(screen.getByText("Last export just now")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(screen.getByText("Last export 1 min ago")).toBeInTheDocument();
  });
});

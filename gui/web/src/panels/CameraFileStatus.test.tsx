import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { videoCameraMedia } from "../test/videoMonitorFixtures";
import { CameraFileStatus } from "./CameraFileStatus";

describe("CameraFileStatus", () => {
  it("offers the place that only a timecode gives, and says so", async () => {
    const use = vi.fn();
    const row = (busy: boolean, start: number | null) => (
      <CameraFileStatus
        media={videoCameraMedia({
          synced: start === null,
          start_to_check_sec: start,
        })}
        name="wide.mov of Ann"
        busy={busy}
        onUsePlace={use}
      />
    );
    const { rerender } = render(row(false, 0));
    expect(screen.getByText("By timecode, worth a look")).toBeInTheDocument();
    const button = screen.getByRole("button", {
      name: "Use this place for wide.mov of Ann",
    });
    await userEvent.click(button);
    expect(use).toHaveBeenCalledOnce();
    rerender(row(true, 0));
    expect(button).toBeGated();
    rerender(row(false, null));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByText(/worth a look/)).not.toBeInTheDocument();
  });
});

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { videoCameraMedia } from "../test/videoMonitorFixtures";
import { CameraFileStatus } from "./CameraFileStatus";

describe("CameraFileStatus", () => {
  it("says where the camera's clock puts a file, and offers to use it", async () => {
    const use = vi.fn();
    const row = (busy: boolean, start: number | null) => (
      <CameraFileStatus
        media={videoCameraMedia({
          synced: start === null,
          proposed:
            start === null
              ? null
              : { lead_source_id: "host-mic", starts_at_sec: start },
        })}
        name="wide.mov of Ann"
        busy={busy}
        onUsePlace={use}
      />
    );
    const { rerender } = render(row(false, 63.24));
    expect(screen.getByText("Needs sync")).toBeInTheDocument();
    const line =
      "The camera's clock suggests that this file starts at 1:03 of the recording. After you use this place, check the lips or a clap in Monitor.";
    expect(screen.getByText(line)).toBeInTheDocument();
    const button = screen.getByRole("button", {
      name: "Use this place for wide.mov of Ann",
      description: line,
    });
    await userEvent.click(button);
    expect(use).toHaveBeenCalledOnce();
    rerender(row(true, -12.4));
    expect(
      screen.getByText(/starts 0:12 before the recording\./),
    ).toBeInTheDocument();
    expect(button).toBeGated();
    rerender(row(false, -0.02));
    expect(
      screen.getByText(/starts at 0:00 of the recording\./),
    ).toBeInTheDocument();
    rerender(row(false, null));
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    expect(screen.queryByText(/clock/)).not.toBeInTheDocument();
  });
});

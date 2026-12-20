import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { videoManifest } from "../test/videoMonitorFixtures";
import { VideoFilmstripBar } from "./VideoFilmstripBar";

describe("VideoFilmstripBar", () => {
  it("renders sprite tiles with percentage CSS coordinates, handles pointer hover + scrub, keyboard nav, and passes axe", async () => {
    const onSeek = vi.fn();
    const manifest = videoManifest({
      duration_sec: 120,
      sprites: [
        {
          sheet_index: 0,
          sha256: "spr000",
          byte_size: 64_000,
          asset_key: "/api/video/sprites/fp-cam-a/0000.jpg",
        },
        {
          sheet_index: 1,
          sha256: "bad",
          byte_size: 64_000,
          asset_key: "javascript:alert(1)",
        },
      ],
    });

    const { container } = render(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        initialSec={10}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Host camera filmstrip",
    });
    const slider = within(region).getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    });
    expect(slider).toHaveAttribute("min", "0");
    expect(slider).toHaveAttribute("max", "120");
    expect(slider).toHaveValue("10");

    // Tiles exist without any unsafe URL surviving onto tile vars
    const tiles = container.querySelectorAll(".video-filmstrip-tile");
    expect(tiles.length).toBeGreaterThan(0);
    const firstTile = tiles[0] as HTMLElement;
    expect(firstTile.dataset.hasSheet).toBe("true");
    expect(firstTile.dataset.hasImage).toBe("true");
    expect(firstTile.style.getPropertyValue("--filmstrip-sheet-url")).toContain(
      "/api/video/sprites/fp-cam-a/0000.jpg",
    );
    expect(container.innerHTML).not.toContain("javascript:");

    // Native range slider updates seek cleanly (backing keyboard & AT steps)
    fireEvent.change(slider, { target: { value: "11" } });
    expect(onSeek).toHaveBeenLastCalledWith(11);

    fireEvent.change(slider, { target: { value: "120" } });
    expect(onSeek).toHaveBeenLastCalledWith(120);

    fireEvent.change(slider, { target: { value: "0" } });
    expect(onSeek).toHaveBeenLastCalledWith(0);

    fireEvent.change(slider, { target: { value: "42" } });
    expect(onSeek).toHaveBeenLastCalledWith(42);

    // Pointer hover previews without committing seek, pointerDown seeks to clicked position
    const rectSpy = vi.spyOn(slider, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      right: 200,
      bottom: 40,
      width: 200,
      height: 40,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });
    const callsBeforeHover = onSeek.mock.calls.length;
    fireEvent.pointerMove(slider, { clientX: 100, buttons: 0 });
    expect(onSeek).toHaveBeenCalledTimes(callsBeforeHover);
    expect(within(region).getByText(/Preview 01:00\.000/)).toBeInTheDocument();

    fireEvent.pointerDown(slider, { clientX: 50, button: 0 });
    expect(onSeek).toHaveBeenLastCalledWith(30);
    fireEvent.pointerLeave(slider);
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    rectSpy.mockRestore();

    await expectNoA11yViolations(container);
  });

  it("renders capped badge on multi-hour durations, pending sprite state when empty, and empty fallback for zero duration", async () => {
    const onSeek = vi.fn();
    const longNoSprites = videoManifest({
      duration_sec: 10_000,
      sprites: [],
    });

    const { rerender, container } = render(
      <VideoFilmstripBar
        cameraId="cam-b"
        cameraLabel="Guest camera"
        manifest={longNoSprites}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Guest camera filmstrip",
    });
    expect(region).toHaveAttribute("data-capped", "true");
    expect(within(region).getByText("Sprites pending")).toBeInTheDocument();
    expect(within(region).getByText(/Capped \(/)).toBeInTheDocument();
    await expectNoA11yViolations(container);

    rerender(
      <VideoFilmstripBar
        cameraId="cam-b"
        cameraLabel="Guest camera"
        manifest={videoManifest({ duration_sec: 0 })}
        onSeek={onSeek}
      />,
    );
    expect(
      screen.getByText(
        "Filmstrip timeline unavailable until camera duration is loaded.",
      ),
    ).toBeInTheDocument();
  });

  it("preserves fractional playhead/duration with step=any, avoids double-seek during pointer drag, and updates when manifest loads late", () => {
    const onSeek = vi.fn();
    const { rerender } = render(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={null}
        initialSec={4.5}
        onSeek={onSeek}
      />,
    );

    expect(
      screen.getByText(
        "Filmstrip timeline unavailable until camera duration is loaded.",
      ),
    ).toBeInTheDocument();

    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={videoManifest({ duration_sec: 120.4 })}
        initialSec={4.5}
        onSeek={onSeek}
      />,
    );

    const slider = screen.getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    });
    expect(slider).toHaveAttribute("step", "any");
    expect(slider).toHaveAttribute("max", "120.4");
    expect(slider).toHaveValue("4.5");

    const rectSpy = vi.spyOn(slider, "getBoundingClientRect").mockReturnValue({
      left: 0,
      top: 0,
      right: 200,
      bottom: 40,
      width: 200,
      height: 40,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    });

    fireEvent.pointerDown(slider, { clientX: 50, button: 0 });
    expect(onSeek).toHaveBeenCalledTimes(1);
    expect(onSeek).toHaveBeenLastCalledWith(30.1);

    // Synchronous native change during pointer press must not overwrite/double-seek
    fireEvent.change(slider, { target: { value: "31" } });
    expect(onSeek).toHaveBeenCalledTimes(1);

    fireEvent.pointerUp(slider);
    fireEvent.change(slider, { target: { value: "42.25" } });
    expect(onSeek).toHaveBeenCalledTimes(2);
    expect(onSeek).toHaveBeenLastCalledWith(42.25);
    rectSpy.mockRestore();
  });
});

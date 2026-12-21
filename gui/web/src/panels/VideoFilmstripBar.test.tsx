import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { videoManifest } from "../test/videoMonitorFixtures";
import {
  ConnectedVideoFilmstripBar,
  VideoFilmstripBar,
} from "./VideoFilmstripBar";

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
    fireEvent.pointerLeave(slider);
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();

    fireEvent.pointerDown(slider, { clientX: 50, button: 0 });
    expect(onSeek).toHaveBeenLastCalledWith(30);
    fireEvent.pointerUp(slider);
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

  it("tracks live external playheadSec updates without pointer-drag jitter", () => {
    const onSeek = vi.fn();
    const manifest = videoManifest({ duration_sec: 100 });
    const { container, rerender } = render(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={10}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Host camera filmstrip",
    });
    const slider = within(region).getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    });
    const trackEl = region.querySelector(
      ".video-filmstrip-track",
    ) as HTMLElement | null;
    expect(slider).toHaveValue("10");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "10.0000%",
    );

    // Scrub via change, advance external playhead, then return to pre-scrub 10s -> stale 25s does not resurrect.
    fireEvent.change(slider, { target: { value: "25" } });
    expect(slider).toHaveValue("25");
    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={35}
        onSeek={onSeek}
      />,
    );
    expect(slider).toHaveValue("35");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "35.0000%",
    );
    expect(slider).toHaveAttribute("aria-valuetext", "00:35.000 of 01:40.000");

    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={10}
        onSeek={onSeek}
      />,
    );
    expect(slider).toHaveValue("10");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "10.0000%",
    );
    expect(slider).toHaveAttribute("aria-valuetext", "00:10.000 of 01:40.000");

    // During an active pointer drag, external ticks do not clobber dragged position.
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
    fireEvent.pointerDown(slider, { clientX: 120, button: 0 });
    expect(slider).toHaveValue("60");

    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={36}
        onSeek={onSeek}
      />,
    );
    expect(slider).toHaveValue("60");

    // Touch / in-track pointerUp (no pointerLeave) clears hover Preview and resumes live tracking.
    fireEvent.pointerUp(slider);
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={42}
        onSeek={onSeek}
      />,
    );
    expect(slider).toHaveValue("42");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "42.0000%",
    );
    expect(slider).toHaveAttribute("aria-valuetext", "00:42.000 of 01:40.000");
    expect(within(region).getByText(/00:42\.000/)).toBeInTheDocument();
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    rectSpy.mockRestore();
    expect(container.querySelector(".video-filmstrip")).toBeInTheDocument();
  });

  it("ConnectedVideoFilmstripBar follows useDawStore.playheadSec and respects explicitPlayheadSec", async () => {
    useDawStore.setState({ playheadSec: 5 });
    const onSeek = vi.fn();
    const manifest = videoManifest({ duration_sec: 100 });

    const { container, rerender } = render(
      <ConnectedVideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Host camera filmstrip",
    });
    const slider = within(region).getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    });
    const trackEl = region.querySelector(
      ".video-filmstrip-track",
    ) as HTMLElement | null;
    expect(slider).toHaveValue("5");

    fireEvent.change(slider, { target: { value: "20" } });
    expect(slider).toHaveValue("20");

    act(() => {
      useDawStore.setState({ playheadSec: 45.2 });
    });
    expect(slider).toHaveValue("45.2");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "45.2000%",
    );
    expect(within(region).getByText(/00:45\.200/)).toBeInTheDocument();

    // explicitPlayheadSec overrides store ticks cleanly.
    rerender(
      <ConnectedVideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        explicitPlayheadSec={12}
        onSeek={onSeek}
      />,
    );
    act(() => {
      useDawStore.setState({ playheadSec: 80 });
    });
    expect(
      within(
        screen.getByRole("region", { name: "Host camera filmstrip" }),
      ).getByRole("slider", { name: "Scrub Host camera filmstrip" }),
    ).toHaveValue("12");
    await expectNoA11yViolations(container);
  });

  it("acquires pointer capture on pointerDown, keeps drag scrubbing across pointerLeave, ignores secondary pointers, and ends cleanly on up/cancel/lostcapture", () => {
    const onSeek = vi.fn();
    const manifest = videoManifest({ duration_sec: 100 });
    const { rerender } = render(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={10}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Host camera filmstrip",
    });
    const slider = within(region).getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    }) as HTMLInputElement;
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

    const capturedIds = new Set<number>();
    const setCaptureSpy = vi.fn((id: number) => {
      capturedIds.add(id);
    });
    const hasCaptureSpy = vi.fn((id: number) => capturedIds.has(id));
    const releaseCaptureSpy = vi.fn((id: number) => {
      capturedIds.delete(id);
    });
    slider.setPointerCapture = setCaptureSpy;
    slider.hasPointerCapture = hasCaptureSpy;
    slider.releasePointerCapture = releaseCaptureSpy;

    // 1. Primary drag acquires pointer capture and survives vertical pointerLeave drift.
    fireEvent.pointerDown(slider, {
      clientX: 50,
      button: 0,
      pointerId: 7,
      pointerType: "touch",
    });
    expect(setCaptureSpy).toHaveBeenCalledWith(7);
    expect(onSeek).toHaveBeenLastCalledWith(25);

    fireEvent.pointerLeave(slider, { pointerId: 7, pointerType: "touch" });
    expect(within(region).getByText(/Preview 00:25\.000/)).toBeInTheDocument();

    // Secondary touch pointer must not hijack or cancel the active drag.
    fireEvent.pointerDown(slider, {
      clientX: 180,
      pointerId: 9,
      pointerType: "touch",
    });
    fireEvent.pointerMove(slider, {
      clientX: 180,
      pointerId: 9,
      pointerType: "touch",
    });
    fireEvent.pointerUp(slider, { pointerId: 9, pointerType: "touch" });
    expect(onSeek).toHaveBeenLastCalledWith(25);

    // Primary pointer move outside strip continues scrubbing; external playhead ticks stay suppressed.
    fireEvent.pointerMove(slider, {
      clientX: 150,
      pointerId: 7,
      pointerType: "touch",
    });
    expect(onSeek).toHaveBeenLastCalledWith(75);
    rerender(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={12}
        onSeek={onSeek}
      />,
    );
    expect(slider).toHaveValue("75");

    // Releasing primary pointer releases capture and restores keyboard range changes.
    fireEvent.pointerUp(slider, { pointerId: 7, pointerType: "touch" });
    expect(releaseCaptureSpy).toHaveBeenCalledWith(7);
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "40" } });
    expect(onSeek).toHaveBeenLastCalledWith(40);

    // 2. pointerCancel ends drag cleanly across vertical drift and restores keyboard changes.
    fireEvent.pointerDown(slider, {
      clientX: 100,
      button: 0,
      pointerId: 11,
      pointerType: "mouse",
    });
    expect(setCaptureSpy).toHaveBeenCalledWith(11);
    fireEvent.pointerLeave(slider, { pointerId: 11, pointerType: "mouse" });
    fireEvent.pointerCancel(slider, { pointerId: 11, pointerType: "mouse" });
    expect(releaseCaptureSpy).toHaveBeenCalledWith(11);
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "55" } });
    expect(onSeek).toHaveBeenLastCalledWith(55);

    // 3. lostPointerCapture ends drag without redundant releasePointerCapture when browser already released it.
    releaseCaptureSpy.mockClear();
    fireEvent.pointerDown(slider, {
      clientX: 40,
      button: 0,
      pointerId: 15,
      pointerType: "mouse",
    });
    expect(setCaptureSpy).toHaveBeenCalledWith(15);
    capturedIds.delete(15);
    fireEvent.lostPointerCapture(slider, {
      pointerId: 15,
      pointerType: "mouse",
    });
    expect(releaseCaptureSpy).not.toHaveBeenCalled();
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();
    fireEvent.change(slider, { target: { value: "65" } });
    expect(onSeek).toHaveBeenLastCalledWith(65);

    rectSpy.mockRestore();
  });

  it("ignores uncaptured cross-strip pointerMove with primary button pressed and resets drag state across readyKey changes", () => {
    const onSeek = vi.fn();
    const manifest = videoManifest({ duration_sec: 100 });
    const { rerender } = render(
      <VideoFilmstripBar
        cameraId="cam-a"
        cameraLabel="Host camera"
        manifest={manifest}
        playheadSec={10}
        onSeek={onSeek}
      />,
    );

    const region = screen.getByRole("region", {
      name: "Host camera filmstrip",
    });
    const slider = within(region).getByRole("slider", {
      name: "Scrub Host camera filmstrip",
    }) as HTMLInputElement;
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

    // Sweeping across with button held from outside (no pointerDown) previews only and never wedges drag.
    fireEvent.pointerMove(slider, { clientX: 120, buttons: 1, pointerId: 3 });
    expect(onSeek).not.toHaveBeenCalled();
    expect(within(region).getByText(/Preview 01:00\.000/)).toBeInTheDocument();

    fireEvent.pointerLeave(slider, { pointerId: 3 });
    expect(within(region).queryByText(/Preview /)).not.toBeInTheDocument();

    fireEvent.pointerMove(slider, { clientX: 40, buttons: 0, pointerId: 3 });
    expect(onSeek).not.toHaveBeenCalled();
    fireEvent.change(slider, { target: { value: "30" } });
    expect(onSeek).toHaveBeenLastCalledWith(30);

    // Mid-drag readyKey change (camera switch) resets hover Preview, drag refs, and keyboard/touch responsiveness.
    fireEvent.pointerDown(slider, {
      clientX: 100,
      button: 0,
      pointerId: 5,
      pointerType: "touch",
    });
    expect(within(region).getByText(/Preview 00:50\.000/)).toBeInTheDocument();

    rerender(
      <VideoFilmstripBar
        cameraId="cam-b"
        cameraLabel="Guest camera"
        manifest={manifest}
        playheadSec={15}
        onSeek={onSeek}
      />,
    );

    const guestRegion = screen.getByRole("region", {
      name: "Guest camera filmstrip",
    });
    const guestSlider = within(guestRegion).getByRole("slider", {
      name: "Scrub Guest camera filmstrip",
    });
    expect(within(guestRegion).queryByText(/Preview /)).not.toBeInTheDocument();
    fireEvent.change(guestSlider, { target: { value: "45" } });
    expect(onSeek).toHaveBeenLastCalledWith(45);
    const guestRectSpy = vi
      .spyOn(guestSlider, "getBoundingClientRect")
      .mockReturnValue({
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
    fireEvent.pointerDown(guestSlider, {
      clientX: 160,
      button: 0,
      pointerId: 6,
      pointerType: "touch",
    });
    expect(onSeek).toHaveBeenLastCalledWith(80);
    fireEvent.pointerUp(guestSlider, { pointerId: 6, pointerType: "touch" });
    guestRectSpy.mockRestore();

    rectSpy.mockRestore();
  });
});

afterEach(() => {
  useDawStore.setState({ playheadSec: 0 });
});

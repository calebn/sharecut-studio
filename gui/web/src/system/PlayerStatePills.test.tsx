import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { Player, type PlayerProps } from "./Player";

const base: PlayerProps = {
  form: "bar",
  playing: false,
  time: "12:04",
  total: "52:10",
  onPlayPause: () => undefined,
};

describe("Player mix pills", () => {
  it("shows Couldn't update mix with a Retry that runs the action", async () => {
    const onAction = vi.fn();
    render(
      <Player
        {...base}
        mixAction={{ kind: "retry", reason: "Disk full", onAction }}
      />,
    );
    expect(screen.getByText("Couldn't update mix")).toBeInTheDocument();
    expectTip(
      screen.getByText("Couldn't update mix").closest(".sys-player-pill"),
      "It plays edited stems meanwhile. Disk full",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Retry mix update" }),
    );
    expect(onAction).toHaveBeenCalledTimes(1);
  });

  it("shows a Refresh mix link beside Mix out of date when the automatic rebuild is paused", async () => {
    const onAction = vi.fn();
    render(
      <Player
        {...base}
        status="Mix out of date"
        mixAction={{ kind: "refresh", onAction }}
      />,
    );
    expect(screen.getByText("Mix out of date")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Refresh mix now" }),
    );
    expect(onAction).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Couldn't update mix")).toBeNull();
  });

  it("offers no button for a stale mix that is on its way", () => {
    render(<Player {...base} state="mix-updating" />);
    expect(screen.getByText("Updating mix")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Refresh mix now" }),
    ).toBeNull();
  });

  it("carries the same actions in the dock", () => {
    render(
      <Player
        {...base}
        form="dock"
        mixAction={{ kind: "retry", onAction: vi.fn() }}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Retry mix update" }),
    ).toBeInTheDocument();
  });

  it("makes the reason reachable by keyboard, beyond the title", () => {
    render(
      <Player
        {...base}
        mixAction={{ kind: "retry", reason: "Disk full", onAction: vi.fn() }}
      />,
    );
    const pill = screen
      .getByText("Couldn't update mix")
      .closest(".sys-player-pill") as HTMLElement;
    expect(pill).toHaveAttribute("tabindex", "0");
    expect(pill).toHaveAccessibleDescription(
      "It plays edited stems meanwhile. Disk full",
    );
  });

  it("renders Synced, Updating, and Offline liveSync pills cleanly across forms and passes axe", async () => {
    const synced = render(<Player {...base} guest liveSync="synced" />);
    expect(screen.getByText("Synced")).toBeInTheDocument();
    await expectNoA11yViolations(synced.container);
    synced.unmount();

    const updating = render(<Player {...base} guest liveSync="updating" />);
    expect(screen.getByText("Updating…")).toBeInTheDocument();
    await expectNoA11yViolations(updating.container);
    updating.unmount();

    // Does not duplicate when state="mix-updating" already renders "Updating mix".
    const dedup = render(
      <Player {...base} guest state="mix-updating" liveSync="updating" />,
    );
    expect(screen.getByText("Updating mix")).toBeInTheDocument();
    expect(screen.queryByText("Updating…")).toBeNull();
    dedup.unmount();

    const offline = render(
      <Player {...base} form="dock" guest liveSync="offline" />,
    );
    expect(
      screen.getByText("Offline — playing last version"),
    ).toBeInTheDocument();
    await expectNoA11yViolations(offline.container);
  });
});

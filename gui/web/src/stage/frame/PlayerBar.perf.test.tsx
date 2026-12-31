import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { memo } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import type { PlayerProps } from "../../system/Player";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { PlayerBar } from "./PlayerBar";

let playerRenders = 0;
let playerChaptersRenders = 0;

vi.mock("../../system/Player", async (importOriginal) => {
  const mod = await importOriginal<typeof import("../../system/Player")>();
  const RealPlayer = mod.Player;
  const CountingPlayer = memo(function CountingPlayer(props: PlayerProps) {
    playerRenders += 1;
    return <RealPlayer {...props} />;
  });
  return { ...mod, Player: CountingPlayer };
});

vi.mock("../../system/PlayerChapters", async (importOriginal) => {
  const mod =
    await importOriginal<typeof import("../../system/PlayerChapters")>();
  const RealPlayerChapters = mod.PlayerChapters;
  const CountingPlayerChapters = memo(function CountingPlayerChapters(
    props: Parameters<typeof RealPlayerChapters>[0],
  ) {
    playerChaptersRenders += 1;
    return <RealPlayerChapters {...props} />;
  });
  return { ...mod, PlayerChapters: CountingPlayerChapters };
});

function hydrateWithChapters() {
  const chapters = Array.from({ length: 60 }, (_, index) => ({
    title: `Chapter ${String(index + 1).padStart(2, "0")}`,
    time: index * 60,
  }));
  useDawStore.getState().hydrate(
    "/tmp/player-perf/episode.sharecut",
    minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: 3600,
      chapters,
    }),
  );
  useDawStore.setState({
    auditionMode: "mix",
    guestMode: null,
    shareCapabilities: null,
    audioError: null,
    editedAudition: "mix",
    shellBreakpoint: "desktop",
    playheadSec: 0,
  });
}

describe("PlayerBar 60Hz playhead isolation", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    hydrateWithChapters();
    playerRenders = 0;
    playerChaptersRenders = 0;
  });

  it("updates the live bar clock on 20 playhead ticks with 0 Player re-renders", () => {
    render(<PlayerBar />);
    expect(
      screen.getByRole("button", { name: /Go to time/ }),
    ).toHaveTextContent("00:00:00.000");
    const initialPlayerRenders = playerRenders;

    for (let i = 1; i <= 20; i += 1) {
      act(() => {
        useDawStore.getState().setPlayheadSec(i * 1.5, "playback");
      });
    }

    expect(playerRenders).toBe(initialPlayerRenders);
    expect(
      screen.getByRole("button", { name: /Go to time/ }),
    ).toHaveTextContent("00:00:30.000");
  });

  it("updates expanded clock & overview slider on 20 ticks with 0 Player and PlayerChapters re-renders, then updates chapter on boundary cross", async () => {
    const user = userEvent.setup();
    const { container } = render(<PlayerBar />);
    await user.click(screen.getByRole("button", { name: "Expand player" }));

    const initialPlayerRenders = playerRenders;
    const initialChaptersRenders = playerChaptersRenders;
    expect(initialChaptersRenders).toBeGreaterThan(0);

    for (let i = 1; i <= 20; i += 1) {
      act(() => {
        useDawStore.getState().setPlayheadSec(i * 1.5, "playback");
      });
    }

    expect(playerRenders).toBe(initialPlayerRenders);
    expect(playerChaptersRenders).toBe(initialChaptersRenders);
    expect(
      screen.getByRole("button", { name: /Go to time/ }),
    ).toHaveTextContent("00:00:30.000");
    const slider = screen.getByRole("slider", { name: "Episode overview" });
    expect(slider).toHaveAttribute("aria-valuenow", "30");
    expect(
      Number.parseFloat(
        container.querySelector<HTMLElement>(".sys-overview-playhead")?.style
          .insetInlineStart ?? "",
      ),
    ).toBeCloseTo((30 / 3600) * 100, 5);

    // Crossing chapter 2 boundary at 60s updates active chapter once.
    act(() => {
      useDawStore.getState().setPlayheadSec(65, "playback");
    });
    expect(screen.getByRole("button", { name: /^Chapter 02/ })).toHaveAttribute(
      "aria-current",
      "true",
    );
    expect(playerChaptersRenders).toBe(initialChaptersRenders + 1);
    await expectNoA11yViolations(container);
  });

  it("updates the dock clock & overview on 20 ticks with 0 Player re-renders", () => {
    useDawStore.setState({
      shellBreakpoint: "phone",
      projectPath: "share:tok-dock",
      guestMode: "comment",
      shareCapabilities: ["view", "play", "comment"],
    });
    const { container } = render(<PlayerBar placement="dock" />);
    const initialPlayerRenders = playerRenders;

    for (let i = 1; i <= 20; i += 1) {
      act(() => {
        useDawStore.getState().setPlayheadSec(i * 1.5, "playback");
      });
    }

    expect(playerRenders).toBe(initialPlayerRenders);
    expect(
      container.querySelector(".sys-listen-dock-elapsed"),
    ).toHaveTextContent("0:30");
    expect(
      screen.getByRole("button", { name: "Comment at 0:30" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("slider", { name: "Episode overview" }),
    ).toHaveAttribute("aria-valuenow", "30");
  });
});

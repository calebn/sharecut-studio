import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { rememberFrozenReview } from "../frozenReview";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";
import { REVERSE_PUBLISHED_REASON } from "./shuttle";

const s = () => useDawStore.getState();

describe("transport.shuttleBack / transport.shuttleForward", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(1_000_000);
    rememberFrozenReview("tok", false);
    clearRegisteredCommands();
    registerDawCommands();
    s().hydrate("/tmp/p.json", minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ isPlaying: false, playheadSec: 0 });
  });
  afterEach(() => {
    vi.useRealTimers();
    rememberFrozenReview("tok", false);
    useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
  });

  it("L plays a paused transport at the chosen speed, then scans above it", async () => {
    s().setPlaybackSpeed(1.25);
    await execute("transport.shuttleForward");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1.25]);
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(2);
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(4);
    expect(s().statusAnnouncement).toContain("4×");
  });

  it("L, J and K at a chosen 2x and 1.25x step the ladder and come back", async () => {
    const rates = async (ids: string[]) => {
      const seen: number[] = [];
      for (const id of ids) {
        await execute(id);
        seen.push(s().playbackRate);
      }
      return seen;
    };
    s().setPlaybackSpeed(2);
    expect(
      await rates([
        "transport.shuttleForward",
        "transport.shuttleForward",
        "transport.shuttleForward",
        "transport.stop",
      ]),
    ).toEqual([2, 4, 4, 2]);
    s().setPlaybackSpeed(1.25);
    useDawStore.setState({ isPlaying: true });
    expect(
      await rates([
        "transport.shuttleForward",
        "transport.shuttleForward",
        "transport.shuttleBack",
        "transport.shuttleBack",
        "transport.shuttleForward",
        "transport.stop",
      ]),
    ).toEqual([2, 4, -1, -2, 1.25, 1.25]);
  });

  it("Space and K return a scan to the chosen speed, while J starts -1x reverse", async () => {
    s().setPlaybackSpeed(1.5);
    for (const reset of [
      () => execute("transport.togglePlay"),
      () => execute("transport.stop"),
    ]) {
      await execute("transport.shuttleForward");
      await execute("transport.shuttleForward");
      expect(s().playbackRate).toBe(2);
      await reset();
      expect(s().playbackRate).toBe(1.5);
    }
    await execute("transport.shuttleForward");
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(2);
    await execute("transport.shuttleBack");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, -1]);
    await execute("transport.stop");
    expect(s().playbackRate).toBe(1.5);
  });

  it("L plays a paused transport at 1x, then steps 2x, 4x and stays at 4x", async () => {
    await execute("transport.shuttleForward");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1]);
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(2);
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(4);
    await execute("transport.shuttleForward");
    expect(s().playbackRate).toBe(4);
    expect(s().statusAnnouncement).toContain("4×");
  });

  it("Space, K and the end of media put the rate back to 1x", async () => {
    for (const reset of [
      () => execute("transport.togglePlay"),
      () => execute("transport.stop"),
      async () => s().setIsPlaying(false),
    ]) {
      await execute("transport.shuttleForward");
      await execute("transport.shuttleForward");
      expect(s().playbackRate).toBe(2);
      await reset();
      expect(s().playbackRate).toBe(1);
    }
  });

  it("a seek keeps the rate", async () => {
    await execute("transport.shuttleForward");
    await execute("transport.shuttleForward");
    await execute("transport.seek", { sec: 5 });
    expect(s().playbackRate).toBe(2);
  });

  it("J plays a paused or forward transport at -1x, then steps -2x, -4x and stays at -4x", async () => {
    s().setPlayheadSec(40);
    await execute("transport.shuttleBack");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, -1]);
    await execute("transport.shuttleBack");
    expect(s().playbackRate).toBe(-2);
    await execute("transport.shuttleBack");
    expect(s().playbackRate).toBe(-4);
    await execute("transport.shuttleBack");
    expect(s().playbackRate).toBe(-4);
    expect(s().statusAnnouncement).toContain("-4×");
  });

  it("Space, K, L and the end of media recover from a reverse scan", async () => {
    s().setPlaybackSpeed(1.5);
    for (const reset of [
      () => execute("transport.togglePlay"),
      () => execute("transport.stop"),
      async () => s().setIsPlaying(false),
    ]) {
      await execute("transport.shuttleBack");
      await execute("transport.shuttleBack");
      expect(s().playbackRate).toBe(-2);
      await reset();
      expect([s().isPlaying, s().playbackRate]).toEqual([false, 1.5]);
    }
    await execute("transport.shuttleBack");
    await execute("transport.shuttleBack");
    await execute("transport.shuttleForward");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1.5]);
  });

  it("J while playing at 4x switches to -1x reverse", async () => {
    s().setPlayheadSec(40);
    for (let i = 0; i < 3; i++) {
      await execute("transport.shuttleForward");
    }
    await execute("transport.shuttleBack");
    expect([s().isPlaying, s().playbackRate]).toEqual([true, -1]);
  });

  it("J announces a refusal on a published review copy without reversing", async () => {
    rememberFrozenReview("tok", true);
    s().hydrate(
      shareProjectKey("tok"),
      minimalProject({ tracks: [sampleTrack()] }),
    );
    await execute("transport.shuttleBack");
    expect(s().isPlaying).toBe(false);
    expect(s().playbackRate).toBe(1);
    expect(s().statusAnnouncement).toBe(REVERSE_PUBLISHED_REASON);
  });

  it("J while following switches to -1x and ends the follow", async () => {
    useDawStore.setState({
      followingClientId: "leader",
      isPlaying: true,
      playbackRate: 1,
    });
    await execute("transport.shuttleBack");
    expect(s().followingClientId).toBeNull();
    expect([s().isPlaying, s().playbackRate]).toEqual([true, -1]);
  });

  it("L while following keeps 2x and ends the follow", async () => {
    useDawStore.setState({
      followingClientId: "leader",
      isPlaying: true,
      playbackRate: 1,
    });
    await execute("transport.shuttleForward");
    expect(s().followingClientId).toBeNull();
    expect(s().playbackRate).toBe(2);
  });

  it("is disabled without a project", async () => {
    useDawStore.setState({ project: null });
    expect((await execute("transport.shuttleBack")).status).toBe("disabled");
    expect((await execute("transport.shuttleForward")).status).toBe("disabled");
  });
});

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { rememberFrozenReview } from "../api/project";
import { shuttleBack, shuttleForward } from "../commands/shuttle";
import { confirmDeadLink } from "../hooks/useDeadLinkWatch";
import { shareProjectKey } from "../shareMode";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  onPlaybackSpeedPrefChange,
  PLAYBACK_SPEED_STORAGE_KEY,
  resetPlaybackSpeedPrefStateForTests,
} from "../utils/playbackSpeedPref";
import { useDawStore } from "./dawStore";
import {
  effectiveChosen,
  playbackSpeedAvailable,
  resetProxyPitchStretchForTests,
  SPEED_UNAVAILABLE_REASON,
  setProxyPitchStretchAvailable,
} from "./playbackSpeed";

const s = () => useDawStore.getState();
const HOST = "/tmp/p.json";

function hydrateHost() {
  s().hydrate(HOST, minimalProject({ tracks: [sampleTrack()] }));
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(1_000_000);
  resetPlaybackSpeedPrefStateForTests();
  resetProxyPitchStretchForTests();
  rememberFrozenReview("tok", false);
  useDawStore.setState({ chosenPlaybackRate: 1, followingClientId: null });
  hydrateHost();
});

afterEach(() => {
  vi.useRealTimers();
  rememberFrozenReview("tok", false);
  resetProxyPitchStretchForTests();
  resetPlaybackSpeedPrefStateForTests();
  localStorage.clear();
  useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
});

describe("playbackSpeedAvailable", () => {
  it("is true for an empty path, a frozen review, and live episodes when pitch stretch is available", () => {
    expect(playbackSpeedAvailable(HOST)).toBe(true);
    expect(playbackSpeedAvailable("")).toBe(true);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(true);
    rememberFrozenReview("tok", true);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(true);
    rememberFrozenReview("tok", false);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(true);
  });

  it("is false on live episodes when the browser cannot run pitch stretch", () => {
    setProxyPitchStretchAvailable(false);
    expect(playbackSpeedAvailable(HOST)).toBe(false);
    expect(playbackSpeedAvailable("")).toBe(true);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(false);
    rememberFrozenReview("tok", true);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(true);
    rememberFrozenReview("tok", false);
    expect(playbackSpeedAvailable(shareProjectKey("tok"))).toBe(false);
  });
});

describe("a frozen-review flip with no hydrate when pitch stretch is unavailable", () => {
  beforeEach(() => {
    setProxyPitchStretchAvailable(false);
  });

  const bootstrap = (frozen: boolean) =>
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(
            JSON.stringify({
              capabilities: ["view"],
              reads_transcript_words: false,
              frozen_review_view: frozen,
              meta: {},
            }),
          ),
      ),
    );
  afterEach(() => vi.unstubAllGlobals());

  it("live to frozen re-applies the chosen speed", async () => {
    useDawStore.setState({ chosenPlaybackRate: 1.5 });
    s().hydrate(shareProjectKey("tok"), minimalProject());
    expect(s().playbackRate).toBe(1);
    bootstrap(true);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(1.5);
    s().setIsPlaying(true);
    expect(s().playbackRate).toBe(1.5);
  });

  it("frozen to live returns the rate to 1", async () => {
    rememberFrozenReview("tok", true);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(1.5);
    expect(s().playbackRate).toBe(1.5);
    bootstrap(false);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(1);
    s().setIsPlaying(true);
    expect(s().playbackRate).toBe(1);
  });

  it("leaves a scan and a follow alone", async () => {
    useDawStore.setState({ chosenPlaybackRate: 1.5 });
    s().hydrate(shareProjectKey("tok"), minimalProject());
    useDawStore.setState({ isPlaying: true, playbackRate: 2 });
    bootstrap(true);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(2);
    rememberFrozenReview("tok", false);
    useDawStore.setState({
      isPlaying: false,
      followingClientId: "x",
      playbackRate: 1.25,
    });
    bootstrap(true);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(1.25);
  });

  it("frozen to live while playing at chosen 2x returns the rate to 1", async () => {
    rememberFrozenReview("tok", true);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(2);
    s().setIsPlaying(true);
    expect(s().playbackRate).toBe(2);
    bootstrap(false);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(1);
  });

  it("frozen to live keeps a 4x scan from chosen 2x and a 2x scan from chosen 1.5x", async () => {
    rememberFrozenReview("tok", true);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(2);
    useDawStore.setState({ isPlaying: true, playbackRate: 4 });
    bootstrap(false);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(4);

    rememberFrozenReview("tok", true);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({ isPlaying: true, playbackRate: 2 });
    bootstrap(false);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(2);
  });

  it("live to frozen while playing at 1x adopts chosen 2x, and leaves a 2x scan alone", async () => {
    useDawStore.setState({ chosenPlaybackRate: 2 });
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setIsPlaying(true);
    expect(s().playbackRate).toBe(1);
    bootstrap(true);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(2);

    rememberFrozenReview("tok", false);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    useDawStore.setState({ isPlaying: true, playbackRate: 2 });
    bootstrap(true);
    await confirmDeadLink("tok");
    expect(s().playbackRate).toBe(2);
  });
});

describe("setPlaybackSpeed", () => {
  it("sets the chosen and the playing rate, persists, and announces", () => {
    s().setPlaybackSpeed(1.5);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe("1.5");
    expect(s().statusAnnouncement).toBe("Playback speed 1.5×");
  });

  it("ignores a value that is not a preset", () => {
    s().setPlaybackSpeed(3);
    s().setPlaybackSpeed(1.3);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1, 1]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBeNull();
  });

  it("cycles 1, 1.25, 1.5, 2 and wraps", () => {
    const seen: number[] = [];
    for (let i = 0; i < 5; i++) {
      s().cyclePlaybackSpeed();
      seen.push(s().chosenPlaybackRate);
    }
    expect(seen).toEqual([1.25, 1.5, 2, 1, 1.25]);
  });

  it("ends a scan and takes the next preset", () => {
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({ playbackRate: 4 });
    s().cyclePlaybackSpeed();
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([2, 2]);
  });

  it("refuses while following and keeps the stored speed", () => {
    s().setPlaybackSpeed(1.25);
    useDawStore.setState({ followingClientId: "leader", playbackRate: 1.02 });
    s().setPlaybackSpeed(2);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.25, 1.02]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe("1.25");
    expect(s().statusAnnouncement).toBe(
      "Speed follows the person you're following.",
    );
  });

  it("works on a live Editor link when pitch stretch is available", () => {
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(2);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([2, 2]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe("2");
    expect(s().statusAnnouncement).toBe("Playback speed 2×");
  });

  it("refuses on a live link when pitch stretch is unavailable and never stores", () => {
    setProxyPitchStretchAvailable(false);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(2);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1, 1]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBeNull();
    expect(s().statusAnnouncement).toBe(SPEED_UNAVAILABLE_REASON);
  });

  it("clamps a live link back to 1x if pitch stretch becomes unavailable at runtime", () => {
    s().hydrate(shareProjectKey("tok"), minimalProject());
    s().setPlaybackSpeed(1.5);
    expect(s().playbackRate).toBe(1.5);
    setProxyPitchStretchAvailable(false);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1]);
    setProxyPitchStretchAvailable(true);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);
  });
});

describe("a chosen speed survives every reset site", () => {
  beforeEach(() => {
    s().setPlaybackSpeed(1.5);
  });

  it("Play through togglePlaying keeps it, and so does Pause", () => {
    s().togglePlaying();
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1.5]);
    s().togglePlaying();
    expect([s().isPlaying, s().playbackRate]).toEqual([false, 1.5]);
  });

  it("setIsPlaying(false), Stop and beginAudition return a scan to it", () => {
    for (const reset of [
      () => s().setIsPlaying(false),
      () => s().stopPlayback(),
      () => s().beginAudition({ playheadSec: 1, untilSec: 2 }),
    ]) {
      useDawStore.setState({ isPlaying: true, playbackRate: 4 });
      reset();
      expect(s().playbackRate).toBe(1.5);
    }
  });

  it("an agent pause returns a scan to it", () => {
    useDawStore.setState({ isPlaying: true, playbackRate: 2 });
    s().applyAgentSession({
      playhead_sec: 0,
      is_playing: false,
      audition_mode: "mix",
      server_seq: 3,
      last_command_id: null,
      query: null,
      region: null,
      origin: "agent",
    } as never);
    expect(s().playbackRate).toBe(1.5);
  });

  it("stopFollow returns to it, not to 1x", () => {
    useDawStore.setState({ followingClientId: "leader", playbackRate: 1.02 });
    s().stopFollow("local");
    expect([s().followingClientId, s().playbackRate]).toEqual([null, 1.5]);
  });

  it("a pause while following leaves the leader's rate", () => {
    useDawStore.setState({
      followingClientId: "leader",
      isPlaying: true,
      playbackRate: 2,
    });
    s().setIsPlaying(false);
    expect(s().playbackRate).toBe(2);
  });

  it("a same-path hydrate keeps rate and chosen; a project switch starts at chosen", () => {
    useDawStore.setState({ playbackRate: 4, isPlaying: true });
    s().hydrate(HOST, minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 4]);
    useDawStore.setState({ isPlaying: false });
    s().hydrate("/tmp/other.json", minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);
  });

  it("a same-path refresh that flips the frozen status re-applies the chosen speed when pitch stretch is unavailable", () => {
    setProxyPitchStretchAvailable(false);
    const key = shareProjectKey("tok");
    rememberFrozenReview("tok", true);
    s().hydrate(key, minimalProject());
    expect(s().playbackRate).toBe(1.5);
    rememberFrozenReview("tok", false);
    s().hydrate(key, minimalProject());
    expect(s().playbackRate).toBe(1);
    rememberFrozenReview("tok", true);
    s().hydrate(key, minimalProject());
    expect(s().playbackRate).toBe(1.5);
  });

  it("a same-path refresh leaves a scan and a followed leader's rate alone", () => {
    useDawStore.setState({ playbackRate: 2, isPlaying: true });
    s().hydrate(HOST, minimalProject());
    expect(s().playbackRate).toBe(2);
    useDawStore.setState({
      isPlaying: false,
      playbackRate: 1.25,
      followingClientId: "leader",
    });
    s().hydrate(HOST, minimalProject());
    expect(s().playbackRate).toBe(1.25);
    useDawStore.setState({ followingClientId: null });
  });

  it("hydrate keeps chosen speed across frozen review, live link, and host, and clamps live episodes when pitch stretch is unavailable", () => {
    rememberFrozenReview("tok", true);
    s().hydrate(shareProjectKey("tok"), minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);
    rememberFrozenReview("tok", false);
    s().hydrate(shareProjectKey("tok2"), minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);

    setProxyPitchStretchAvailable(false);
    s().hydrate(shareProjectKey("tok3"), minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1]);
    s().hydrate(HOST, minimalProject());
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1]);
  });

  it("a live link keeps chosen speed through Play and Stop, and clamps to 1x when pitch stretch is unavailable", () => {
    s().hydrate(shareProjectKey("tok2"), minimalProject());
    s().togglePlaying();
    expect(s().playbackRate).toBe(1.5);
    s().stopPlayback();
    expect(s().playbackRate).toBe(1.5);

    setProxyPitchStretchAvailable(false);
    s().togglePlaying();
    expect(s().playbackRate).toBe(1);
    s().stopPlayback();
    expect(s().playbackRate).toBe(1);
    expect(s().chosenPlaybackRate).toBe(1.5);
  });
});

describe("shuttle from a chosen speed", () => {
  beforeEach(() => {
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({ isPlaying: false, playheadSec: 20 });
  });

  it("L starts at the chosen speed, then scans 2x and 4x", () => {
    shuttleForward();
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1.5]);
    shuttleForward();
    expect(s().playbackRate).toBe(2);
    shuttleForward();
    expect(s().playbackRate).toBe(4);
    shuttleForward();
    expect(s().playbackRate).toBe(4);
  });

  it("with 2x chosen L goes 2x then 4x", () => {
    s().setPlaybackSpeed(2);
    shuttleForward();
    expect(s().playbackRate).toBe(2);
    shuttleForward();
    expect(s().playbackRate).toBe(4);
  });

  it("K and Space come back to the chosen speed, while J starts reverse without changing chosen speed", () => {
    for (const back of [() => s().togglePlaying(), () => s().stopPlayback()]) {
      shuttleForward();
      shuttleForward();
      expect(s().playbackRate).toBe(2);
      back();
      expect(s().playbackRate).toBe(1.5);
      expect(s().chosenPlaybackRate).toBe(1.5);
      expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe("1.5");
      useDawStore.setState({ isPlaying: false });
    }
    shuttleForward();
    shuttleForward();
    expect(s().playbackRate).toBe(2);
    shuttleBack();
    expect([s().isPlaying, s().playbackRate]).toEqual([true, -1]);
    expect(s().chosenPlaybackRate).toBe(1.5);
    shuttleForward();
    expect([s().isPlaying, s().playbackRate]).toEqual([true, 1.5]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBe("1.5");
  });
});

describe("effectiveChosen", () => {
  it("keeps chosen speed on a live link, falling back to 1x when pitch stretch is unavailable", () => {
    expect(
      effectiveChosen({
        projectPath: shareProjectKey("tok"),
        chosenPlaybackRate: 2,
      }),
    ).toBe(2);
    setProxyPitchStretchAvailable(false);
    expect(
      effectiveChosen({
        projectPath: shareProjectKey("tok"),
        chosenPlaybackRate: 2,
      }),
    ).toBe(1);
  });
});

describe("a speed chosen in another tab", () => {
  let off: () => void = () => {};

  beforeEach(() => {
    off = onPlaybackSpeedPrefChange((speed) => s().adoptPlaybackSpeed(speed));
  });

  afterEach(() => off());

  const otherTab = (key: string | null, newValue: string | null) =>
    window.dispatchEvent(
      new StorageEvent("storage", {
        key,
        newValue,
        storageArea: window.localStorage,
      }),
    );

  it("moves a playback at the chosen speed, without storing or announcing it again", () => {
    useDawStore.setState({ statusAnnouncement: "" });
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);
    expect(localStorage.getItem(PLAYBACK_SPEED_STORAGE_KEY)).toBeNull();
    expect(s().statusAnnouncement).toBe("");
  });

  it("leaves a scan at its rate and returns to the new speed after it", () => {
    s().setPlaybackSpeed(1.25);
    useDawStore.setState({ playbackRate: 4, isPlaying: true });
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "2");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([2, 4]);
    s().togglePlaying();
    expect(s().playbackRate).toBe(2);
  });

  it("leaves a followed leader's rate alone", () => {
    useDawStore.setState({ followingClientId: "leader", playbackRate: 1.02 });
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "2");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([2, 1.02]);
  });

  it("adopts chosen speed on a live Editor link, and keeps 1x when pitch stretch is unavailable", () => {
    s().hydrate(shareProjectKey("tok"), minimalProject());
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "1.5");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1.5, 1.5]);

    setProxyPitchStretchAvailable(false);
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "2");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([2, 1]);
  });

  it("reads a value that is not a preset, or cleared storage, as 1x and ignores other keys", () => {
    s().setPlaybackSpeed(2);
    otherTab("sharecut.theme", "dark");
    expect(s().chosenPlaybackRate).toBe(2);
    otherTab(PLAYBACK_SPEED_STORAGE_KEY, "3");
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1, 1]);
    s().setPlaybackSpeed(1.5);
    otherTab(null, null);
    expect([s().chosenPlaybackRate, s().playbackRate]).toEqual([1, 1]);
  });
});

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { rememberFrozenReview } from "../../api/project";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import {
  resetProxyPitchStretchForTests,
  SPEED_UNAVAILABLE_REASON,
  setProxyPitchStretchAvailable,
} from "../../state/playbackSpeed";
import {
  minimalProject,
  sampleTrack,
  sessionRoster,
} from "../../test/fixtures";
import { usePlayerProps } from "./usePlayerProps";

const s = () => useDawStore.getState();

function open(path: string) {
  s().hydrate(
    path,
    minimalProject({
      tracks: [sampleTrack({ stem_is_fresh: true })],
      timeline_duration_sec: 100,
    }),
  );
}

const props = (form: "bar" | "dock" | "expanded" = "bar") =>
  renderHook(() => usePlayerProps(form, () => undefined)).result.current;

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  resetProxyPitchStretchForTests();
  useDawStore.setState({
    chosenPlaybackRate: 1,
    followingClientId: null,
    shellBreakpoint: "desktop",
  });
  open("/tmp/player-props/speed.sharecut");
});

afterEach(() => {
  rememberFrozenReview("tok", false);
  resetProxyPitchStretchForTests();
  useDawStore.setState({
    chosenPlaybackRate: 1,
    playbackRate: 1,
    shellBreakpoint: "desktop",
  });
  localStorage.clear();
});

describe("usePlayerProps speed", () => {
  it("passes the chosen speed, the next preset and no scan", () => {
    s().setPlaybackSpeed(1.5);
    expect(props().speed).toMatchObject({
      rate: 1.5,
      next: 2,
      scan: false,
      disabledReason: undefined,
    });
  });

  it("marks a shuttle scan and shows its rate", () => {
    s().setPlaybackSpeed(1.5);
    act(() => useDawStore.setState({ playbackRate: 4 }));
    expect(props().speed).toMatchObject({ rate: 4, next: 2, scan: true });
  });

  it("pressing it cycles the stored speed and announces it", () => {
    props().speed?.onCycle();
    expect(s().chosenPlaybackRate).toBe(1.25);
    expect(s().statusAnnouncement).toBe("Playback speed 1.25×");
  });

  it("is absent on the phone bar and present on the phone dock and expanded card", () => {
    useDawStore.setState({ shellBreakpoint: "phone" });
    expect(props("bar").speed).toBeUndefined();
    expect(props("dock").speed).toBeDefined();
    expect(props("expanded").speed).toBeDefined();
  });

  it("is disabled with the leader's name while following, showing their rate", () => {
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({
      followingClientId: "leader",
      playbackRate: 1.02,
      sessionClients: sessionRoster([
        {
          client_id: "leader",
          role: "viewer",
          last_seen_ns: 1,
          meta: { display_name: "Maya", color_index: 2 },
        },
      ]),
    });
    expect(props().speed).toMatchObject({
      rate: 1,
      scan: false,
      disabledReason: "Following Maya. Speed follows them.",
    });
  });

  it("says the same name as the card when two people are both called Guest", () => {
    const guest = (client_id: string, seat: number) => ({
      client_id,
      role: "viewer",
      label: "Guest",
      seat: { base: "Guest", n: seat },
      access: { kind: "guest" as const, link_role: "viewer" as const },
      last_seen_ns: 1,
      meta: { display_name: "Guest", color_index: 2 },
    });
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({
      followingClientId: "g3",
      playbackRate: 1.02,
      sessionClients: sessionRoster([
        guest("g1", 1),
        guest("g2", 2),
        guest("g3", 3),
      ]),
    });
    const hook = props();
    expect(hook.speed?.disabledReason).toBe(
      "Following Guest ·3. Speed follows them.",
    );
    expect(hook.following).toMatchObject({
      name: "Guest ·3",
      srName: "Guest 3",
    });
  });

  it("keeps the leader's stored name once they leave the roster", () => {
    s().setPlaybackSpeed(1.5);
    useDawStore.setState({
      followingClientId: "gone",
      followingName: "Guest ·3",
      followingSrName: "Guest 3",
      playbackRate: 1.02,
      sessionClients: sessionRoster([]),
    });
    const hook = props();
    expect(hook.following).toMatchObject({
      name: "Guest ·3",
      srName: "Guest 3",
    });
    expect(hook.speed?.disabledReason).toBe(
      "Following Guest ·3. Speed follows them.",
    );
    useDawStore.setState({ followingName: null, followingSrName: null });
    expect(props().following?.name).toBe("someone");
  });

  it("is enabled on a link to the live episode when pitch stretch is available, and updates immediately on fallback", () => {
    open("share:tok");
    const hook = renderHook(() => usePlayerProps("dock", () => undefined));
    expect(hook.result.current.speed).toMatchObject({
      rate: 1,
      disabledReason: undefined,
    });
    act(() => s().setPlaybackSpeed(1.5));
    expect(hook.result.current.speed).toMatchObject({
      rate: 1.5,
      disabledReason: undefined,
    });
    act(() => setProxyPitchStretchAvailable(false));
    expect(hook.result.current.speed).toMatchObject({
      rate: 1,
      disabledReason: SPEED_UNAVAILABLE_REASON,
    });
  });

  it("is enabled on a review link that plays a published version even when live pitch stretch is unavailable", () => {
    setProxyPitchStretchAvailable(false);
    rememberFrozenReview("tok", true);
    open("share:tok");
    s().setPlaybackSpeed(2);
    expect(props("dock").speed).toMatchObject({
      rate: 2,
      disabledReason: undefined,
    });
  });
});

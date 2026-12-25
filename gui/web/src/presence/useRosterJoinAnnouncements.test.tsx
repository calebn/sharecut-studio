import "fake-indexeddb/auto";
import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { StageFrame } from "../stage/frame/StageFrame";
import { useDawStore } from "../state/dawStore";
import { presenceProjectInitial } from "../state/presenceSlice";
import { minimalProject } from "../test/fixtures";
import { stubMatchMedia } from "../test/matchMedia";
import type { SessionClient } from "../types/session";
import { setRoleBubbleUp } from "../utils/roleBubble";

const PROJECT = "/tmp/roster/episode.sharecut";
const ME = "viewer-me";
const GRACE_MS = 5_000;

function row(
  clientId: string,
  kind: "host" | "guest" | "agent",
  base: string,
  n = 1,
): SessionClient {
  return {
    client_id: clientId,
    role: "viewer",
    access: { kind },
    seat: { base, n },
    last_seen_ns: Date.now() * 1e6,
  };
}

const me = () => row(ME, "host", "Host");
const ava = () => row("guest-a", "guest", "Ava");
const sam = () => row("guest-s", "guest", "Sam");

function roster(...others: SessionClient[]) {
  act(() => {
    useDawStore.getState().setSessionClients([me(), ...others]);
  });
}

function wait(ms: number) {
  act(() => {
    vi.advanceTimersByTime(ms);
  });
}

function said() {
  return useDawStore.getState().statusAnnouncement;
}

function silence() {
  act(() => {
    useDawStore.setState({ statusAnnouncement: "" });
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  stubMatchMedia(false);
  useDawStore.getState().hydrate(PROJECT, minimalProject());
  useDawStore.setState({
    ...presenceProjectInitial(),
    stage: "edit",
    guestMode: null,
    statusAnnouncement: "",
    followingClientId: null,
  });
  useDawStore.getState().setLocalClientId(ME);
  render(<StageFrame>{() => <p>body</p>}</StageFrame>);
});

afterEach(() => {
  setRoleBubbleUp(false);
  vi.useRealTimers();
});

describe("episode roster announcements", () => {
  it("says nothing for the roster present on first load", () => {
    roster(ava(), sam());
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("speaks a join at once and a leave after the grace, by name", () => {
    roster();
    roster(ava());
    expect(said()).toBe("Ava joined");
    roster();
    wait(GRACE_MS - 1);
    expect(said()).toBe("Ava joined");
    wait(1);
    expect(said()).toBe("Ava left");
  });

  it("puts several arrivals in one message", () => {
    roster();
    roster(ava(), sam());
    expect(said()).toBe("Ava joined. Sam joined");
  });

  it("says nothing for someone who is back within the grace", () => {
    roster(ava());
    roster();
    wait(GRACE_MS - 1);
    roster(ava());
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("does not repeat the roster after this tab reconnects", () => {
    roster(ava());
    act(() => {
      useDawStore.getState().setSessionRosterOffline();
    });
    wait(60_000);
    expect(said()).toBe("");
    roster(ava(), sam());
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("lets others come back after the server restarts", () => {
    roster(ava());
    act(() => {
      useDawStore.getState().setSessionRosterOffline();
    });
    roster();
    wait(GRACE_MS - 1);
    roster(ava());
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("never announces this person's other tab", () => {
    roster();
    roster(row("viewer-other", "host", "Host", 2));
    roster();
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("speaks a guest's second tab under the name its face shows", () => {
    roster(ava());
    roster(ava(), row("guest-a2", "guest", "Ava", 2));
    expect(said()).toBe("Ava 2 joined");
  });

  it("counts one agent with two connections once", () => {
    roster();
    roster(row("agent-1", "agent", "Claude"));
    expect(said()).toBe("Claude joined");
    silence();
    roster(
      row("agent-1", "agent", "Claude"),
      row("agent-2", "agent", "Claude", 2),
    );
    roster(row("agent-2", "agent", "Claude", 2));
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("does not repeat the followed leader's leave", () => {
    roster(ava());
    act(() => {
      useDawStore.getState().startFollow("guest-a");
    });
    roster();
    act(() => {
      useDawStore.getState().stopFollow("left");
    });
    expect(said()).toBe("Ava left");
    silence();
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  describe.each([
    { leader: "guest", viewer: "host", self: me, them: ava, name: "Ava" },
    {
      leader: "host",
      viewer: "guest",
      self: () => row("guest-me", "guest", "Sam"),
      them: () => row("host-tab", "host", "Host"),
      name: "Host",
    },
  ])("$viewer following the $leader", ({ self, them, name }) => {
    const see = (...others: SessionClient[]) =>
      act(() => {
        useDawStore.getState().setSessionClients([self(), ...others]);
      });

    const followThenLose = () => {
      act(() => {
        useDawStore.getState().startFollow(them().client_id);
      });
      see();
      act(() => {
        useDawStore.getState().stopFollow("left");
      });
      expect(said()).toBe(`${name} left`);
      silence();
    };

    const leaveForGood = () => {
      silence();
      see();
      wait(GRACE_MS);
      expect(said()).toBe(`${name} left`);
    };

    beforeEach(() => {
      act(() => {
        useDawStore.getState().setLocalClientId(self().client_id);
      });
      see(them());
      followThenLose();
    });

    it("hears a reload as a return, and the later leave", () => {
      wait(GRACE_MS - 1);
      see(them());
      expect(said()).toBe(`${name} joined`);
      leaveForGood();
    });

    it("hears the later leave after they left and rejoined", () => {
      wait(GRACE_MS);
      expect(said()).toBe("");
      see(them());
      expect(said()).toBe(`${name} joined`);
      leaveForGood();
    });
  });

  it("speaks the leave of a leader whose own leader left first", () => {
    const sharing = (following: string) => ({ ...sam(), meta: { following } });
    roster(sharing("guest-a"), ava());
    act(() => {
      useDawStore.getState().startFollow("guest-s");
    });
    roster(sharing("guest-a"));
    act(() => {
      useDawStore.getState().stopFollow("left");
    });
    wait(GRACE_MS);
    roster();
    wait(GRACE_MS);
    expect(said()).toBe("Sam left");
  });

  it("stays silent on Deliver, where background changes never speak", () => {
    roster();
    act(() => {
      useDawStore.setState({ stage: "deliver" });
    });
    silence();
    roster(ava());
    roster();
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("drops a line while a role bubble holds the status slot", () => {
    roster();
    setRoleBubbleUp(true);
    silence();
    roster(ava());
    expect(said()).toBe("");
  });

  it("never queues a leave that happened while a role bubble was up", () => {
    roster(ava());
    setRoleBubbleUp(true);
    roster();
    setRoleBubbleUp(false);
    wait(GRACE_MS);
    expect(said()).toBe("");
  });

  it("starts over, silently, when the project changes", () => {
    roster(ava());
    act(() => {
      useDawStore
        .getState()
        .hydrate("/tmp/other/episode.sharecut", minimalProject());
      useDawStore.getState().setLocalClientId(ME);
    });
    silence();
    roster(sam());
    wait(GRACE_MS);
    expect(said()).toBe("");
  });
});

import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { rememberFrozenReview } from "../../frozenReview";
import { AUTO_MIX_PREF_KEY } from "../../hooks/autoMixPref";
import { editHeadOf } from "../../hooks/useAutoRefreshMix";
import { useDawStore } from "../../state/dawStore";
import { noteReviewTransportFailure } from "../../state/hostReach";
import {
  noteGuestManifestUpdating,
  noteGuestWsState,
} from "../../state/liveReviewSync";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../../test/fixtures";
import { parseHistoryEntryId } from "../../types/project";
import {
  AUDIO_WAITING_HOST,
  NO_PREVIEW_ERROR,
  RECONNECT_FOR_SAVED_AUDIO,
  RELEASED_AUDIO_ASK_HOST,
  WAITING_FOR_SNAPSHOT,
} from "../../utils/audioErrorLabel";
import { mixRebuildKey, staleRenderBreakdown } from "../../utils/staleRender";
import { usePlayerProps } from "./usePlayerProps";

const STALE = {
  needs_rerender: true,
  reconciliation: { stale: false },
  premix: { exists: true },
} as const;

beforeEach(() => {
  rememberFrozenReview("tok", false);
  useDawStore.setState({ stage: "edit" });
  clearRegisteredCommands();
  registerDawCommands();
});

afterEach(() => {
  rememberFrozenReview("tok", false);
});

const BEHIND = {
  ...STALE,
  premix: { exists: true, is_stale: true },
} as const;

const REBUILDING = {
  ...STALE,
  premix: {
    exists: true,
    is_stale: true,
    rebuilding: true,
    rebuilding_until: Date.now() / 1000 + 600,
  },
} as const;

const EXPIRED_REBUILD = {
  ...STALE,
  premix: {
    exists: true,
    is_stale: true,
    rebuilding: true,
    rebuilding_until: Date.now() / 1000 - 10,
  },
} as const;

type RenderStatusFixture =
  typeof STALE | typeof BEHIND | typeof REBUILDING | typeof EXPIRED_REBUILD;

function defaultCapabilities(
  guestMode: "view" | "comment" | "edit" | null,
): string[] | null {
  if (guestMode === "edit") return ["play", "comment", "suggest", "edit"];
  if (guestMode === "comment") return ["play", "comment"];
  if (guestMode === "view") return ["play"];
  return null;
}

function join(
  guestMode: "view" | "comment" | "edit" | null,
  tracks = true,
  render_status: RenderStatusFixture = STALE,
  shareCapabilities: string[] | null = defaultCapabilities(guestMode),
) {
  useDawStore.getState().hydrate(
    guestMode ? "share:tok" : "/tmp/player-props/episode.sharecut",
    minimalProject({
      tracks: tracks ? [sampleTrack({ stem_is_fresh: true })] : [],
      render_status,
      timeline_duration_sec: 100,
    }),
    guestMode ?? undefined,
    shareCapabilities,
  );
  useDawStore.setState({ guestMode, audioError: null });
}

const props = () =>
  renderHook(() => usePlayerProps("bar", () => undefined)).result.current;

describe("usePlayerProps status for a guest", () => {
  it.each(["view", "comment", "edit"] as const)(
    "passes no mix status to a %s guest whose frozen mix the host has since edited",
    (mode) => {
      join(mode);
      expect(props().status).toBeUndefined();
    },
  );

  it.each(["view", "comment", "edit"] as const)(
    "tells a %s guest the mix is out of date when the server says the mix they hear is behind",
    (mode) => {
      join(mode, true, BEHIND);
      expect(props().status).toBe("Mix out of date");
    },
  );

  it("does not tell a guest the mix is out of date when only the transcript is behind", () => {
    join("comment", true, {
      needs_rerender: true,
      reconciliation: { stale: true },
      premix: { exists: true, is_stale: false },
    } as unknown as typeof STALE);
    expect(props().status).toBeUndefined();
  });

  it("keeps No mix yet for a guest when Play found nothing to preview", () => {
    join("comment");
    useDawStore.setState({ audioError: NO_PREVIEW_ERROR });
    expect(props().status).toBe("No mix yet");
  });

  it("reads No mix yet, not out of date, when Play found nothing to preview on a behind mix", () => {
    join("comment", true, BEHIND);
    useDawStore.setState({ audioError: NO_PREVIEW_ERROR });
    expect(props().status).toBe("No mix yet");
  });

  it("keeps the play-unavailable reason for a guest", () => {
    join("comment", false);
    const p = props();
    expect(p.status).toBe("Import audio to play.");
    expect(p.playUnavailable).toBe(true);
  });

  it("passes no stale status for a share key whose guest mode is not set yet", () => {
    join("view");
    useDawStore.setState({ guestMode: null });
    expect(props().status).toBeUndefined();
  });

  it("tells the host Play is unavailable on Record and again available off it", () => {
    join(null);
    useDawStore.setState({ stage: "record" });
    const p = props();
    expect(p.status).toBe("Record has no player.");
    expect(p.playUnavailable).toBe(true);
    useDawStore.setState({ stage: "edit" });
    expect(props().playUnavailable).toBe(false);
  });

  it("keeps the mix status for the host while the automatic rebuild is paused, and offers Refresh", () => {
    window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
    try {
      join(null);
      expect(props().status).toBe("Mix out of date");
      expect(props().mixAction?.kind).toBe("refresh");
      useDawStore.setState({ audioError: NO_PREVIEW_ERROR });
      expect(props().status).toBe("No mix yet");
      expect(props().mixAction).toBeUndefined();
    } finally {
      window.localStorage.removeItem(AUTO_MIX_PREF_KEY);
    }
  });

  it("shows Updating mix, not Mix out of date, for a host whose mix is on its way", () => {
    join(null);
    const p = props();
    expect(p.state).toBe("mix-updating");
    expect(p.status).toBeUndefined();
    expect(p.mixAction).toBeUndefined();
  });

  it("does not show another project's failure", () => {
    join(null);
    useDawStore.getState().setMixRefreshFailed({
      epoch: useDawStore.getState().projectEpoch + 1,
      key: "k",
      editHead: null,
      reason: "Render preview failed",
    });
    expect(props().mixAction).toBeUndefined();
    expect(props().state).toBe("mix-updating");
  });

  it("does not say Updating mix while a pipeline job holds the renderer", () => {
    join(null);
    useDawStore.setState({
      pipelineJob: pipelineJobSnapshot({
        id: "p1",
        kind: "pipeline",
        status: "running",
      }),
    });
    const p = props();
    expect(p.state).toBe("ready");
    expect(p.status).toBe("Mix out of date");
    useDawStore.setState({ pipelineJob: null });
  });

  it("offers Refresh to a share Editor, whose mix the app cannot rebuild by itself", () => {
    join("edit", true, BEHIND);
    useDawStore.setState({
      shareCapabilities: ["play", "comment", "suggest", "edit"],
    });
    const p = props();
    expect(p.status).toBe("Mix out of date");
    expect(p.state).toBe("ready");
  });

  it("shows Couldn't update mix with Retry once the automatic rebuild gave up", () => {
    join(null);
    const shown = useDawStore.getState().project;
    useDawStore.getState().setMixRefreshFailed({
      epoch: useDawStore.getState().projectEpoch,
      key: mixRebuildKey(staleRenderBreakdown(shown)) ?? "",
      editHead: shown ? editHeadOf(shown) : null,
      reason: "Render preview failed",
    });
    const p = props();
    expect(p.status).toBeUndefined();
    expect(p.state).toBe("ready");
    expect(p.mixAction).toMatchObject({
      kind: "retry",
      reason: "Render preview failed",
    });
    p.mixAction?.onAction();
    expect(useDawStore.getState().mixRefreshFailed).toBeNull();
  });

  it("shows Updating mix instead of Mix out of date for an Editor guest while rebuilding", () => {
    join("edit", true, REBUILDING);
    const p = props();
    expect(p.state).toBe("mix-updating");
    expect(p.status).toBeUndefined();
  });

  it("drops Updating mix for an Editor guest once rebuilding_until expires", () => {
    join("edit", true, EXPIRED_REBUILD);
    const p = props();
    expect(p.state).toBe("ready");
    expect(p.status).toBe("Mix out of date");
  });

  it.each(["view", "comment"] as const)(
    "shows Updating mix for live %s guests while premix.rebuilding is active",
    (mode) => {
      join(mode, true, REBUILDING);
      const p = props();
      expect(p.state).toBe("mix-updating");
      expect(p.status).toBeUndefined();
    },
  );

  it.each(["view", "comment"] as const)(
    "keeps pinned %s guests unaffected by premix.rebuilding",
    (mode) => {
      rememberFrozenReview("tok", true);
      join(mode, true, REBUILDING);
      const p = props();
      expect(p.state).toBe("ready");
      expect(p.status).toBe("Mix out of date");
    },
  );

  it("keeps the host driven by renderPreviewBusy rather than premix.rebuilding", () => {
    window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
    try {
      join(null, true, REBUILDING);
      useDawStore.setState({ renderPreviewBusy: false });
      expect(props().state).toBe("ready");
      useDawStore.setState({ renderPreviewBusy: true });
      expect(props().state).toBe("mix-updating");
      useDawStore.setState({ renderPreviewBusy: false });
    } finally {
      window.localStorage.removeItem(AUTO_MIX_PREF_KEY);
    }
  });

  it("re-evaluates an idle Editor guest automatically when rebuilding_until elapses", () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(1_700_000_000_000);
      useDawStore.getState().hydrate(
        "share:tok",
        minimalProject({
          tracks: [sampleTrack({ stem_is_fresh: true })],
          render_status: {
            needs_rerender: true,
            reconciliation: { stale: false },
            premix: {
              exists: true,
              is_stale: true,
              rebuilding: true,
              rebuilding_until: 1_700_000_005,
            },
          },
          timeline_duration_sec: 100,
        }),
        "edit",
        ["play", "comment", "suggest", "edit"],
      );
      useDawStore.setState({ guestMode: "edit", audioError: null });

      const { result } = renderHook(() =>
        usePlayerProps("bar", () => undefined),
      );
      expect(result.current.state).toBe("mix-updating");
      expect(result.current.status).toBeUndefined();

      act(() => {
        vi.advanceTimersByTime(5002);
      });

      expect(result.current.state).toBe("ready");
      expect(result.current.status).toBe("Mix out of date");
    } finally {
      vi.useRealTimers();
    }
  });

  it("exposes Synced, Updating, and Offline liveSync states for unpinned live guests only", () => {
    // Unpinned live guest starts Synced when fresh.
    join("comment");
    expect(props().liveSync).toBe("synced");

    // In-flight manifest fetch flips liveSync to updating.
    act(() => noteGuestManifestUpdating("tok", true));
    expect(props().liveSync).toBe("updating");
    act(() => noteGuestManifestUpdating("tok", false));
    expect(props().liveSync).toBe("synced");

    // Rebuilding mix flips state to mix-updating and liveSync to updating.
    join("comment", true, REBUILDING);
    expect(props().state).toBe("mix-updating");
    expect(props().liveSync).toBe("updating");

    // WS drop flips liveSync to offline and suppresses mix-updating while offline.
    act(() => noteGuestWsState("tok", false));
    expect(props().liveSync).toBe("offline");
    expect(props().state).toBe("ready");
    act(() => noteGuestWsState("tok", true));

    // Host unreachable also reports offline.
    act(() => {
      noteReviewTransportFailure("tok");
      noteReviewTransportFailure("tok");
    });
    expect(props().liveSync).toBe("offline");

    // Offline saved copy (guestMode="view", shareCapabilities=null) reports offline
    // immediately and suppresses mix-updating even before any WS timeout.
    join("view", true, REBUILDING, null);
    expect(props().liveSync).toBe("offline");
    expect(props().state).toBe("ready");

    // Active audio error suppresses offline pill so it never contradicts Failed to load audio.
    useDawStore.setState({ audioError: "Failed to load audio" });
    expect(props().state).toBe("error");
    expect(props().liveSync).toBeUndefined();
    useDawStore.setState({ audioError: null });

    // Pinned/frozen review never gets liveSync.
    rememberFrozenReview("tok", true);
    join("comment");
    expect(props().liveSync).toBeUndefined();

    // Host never gets liveSync.
    rememberFrozenReview("tok", false);
    join(null);
    expect(props().liveSync).toBeUndefined();
  });
});

describe("an audio error on a phone, where the player has room for its icon only", () => {
  type Form = Parameters<typeof usePlayerProps>[0];
  const show = (form: Form, shellBreakpoint: "phone" | "desktop") => {
    join("comment");
    useDawStore.setState({ feedbackToast: null, shellBreakpoint });
    return renderHook(
      (props: { form: Form }) => usePlayerProps(props.form, () => undefined),
      { initialProps: { form } },
    );
  };
  const fail = (audioError: string | null, forMs = 2000) => {
    act(() => useDawStore.setState({ audioError }));
    act(() => void vi.advanceTimersByTime(forMs));
  };
  const said = () => useDawStore.getState().feedbackToast;
  const dismiss = () =>
    act(() => useDawStore.setState({ feedbackToast: null }));

  beforeEach(() => vi.useFakeTimers());
  afterEach(() => {
    act(() =>
      useDawStore.setState({
        audioError: null,
        feedbackToast: null,
        shellBreakpoint: "desktop",
      }),
    );
    vi.useRealTimers();
  });

  it("says a waiting message even where the player has room for its words", () => {
    show("expanded", "desktop");
    fail(AUDIO_WAITING_HOST);
    expect(said()?.message).toBe(AUDIO_WAITING_HOST);
  });

  it("Retry on a waiting message asks again and leaves playback on", () => {
    const { result } = show("bar", "desktop");
    useDawStore.setState({ isPlaying: true });
    fail(AUDIO_WAITING_HOST, 0);
    act(() => result.current.onRetry?.());
    expect(useDawStore.getState().audioError).toBeNull();
    expect(useDawStore.getState().isPlaying).toBe(true);
  });

  it.each(["bar", "dock"] as const)(
    "is said in words in the %s, and again when a retry fails",
    (form) => {
      show(form, "phone");
      expect(said()).toBeNull();
      fail(RELEASED_AUDIO_ASK_HOST);
      expect(said()).toMatchObject({
        message: RELEASED_AUDIO_ASK_HOST,
        tone: "error",
      });
      dismiss();
      fail(null);
      expect(said()).toBeNull();
      fail(RELEASED_AUDIO_ASK_HOST);
      expect(said()?.message).toBe(RELEASED_AUDIO_ASK_HOST);
      fail("Failed to load audio (mix)");
      expect(said()?.message).toBe("Audio failed to load.");
    },
  );

  it("is said on a phone held sideways too", () => {
    show("dock", "desktop");
    act(() => useDawStore.setState({ handheldLandscape: true }));
    fail(RELEASED_AUDIO_ASK_HOST);
    expect(said()?.message).toBe(RELEASED_AUDIO_ASK_HOST);
    act(() => useDawStore.setState({ handheldLandscape: false }));
  });

  it("leaves an edit's Undo alone while the sound catches up", () => {
    const undo = parseHistoryEntryId("h-move");
    show("bar", "phone");
    act(() => useDawStore.getState().announceStatus("Moved clip", { undo }));
    // A mix that is being made can hold it up for many seconds.
    fail(WAITING_FOR_SNAPSHOT, 20_000);
    // A save that lands in between can turn the wait into an error.
    fail("Proxy inputs changed; retry", 5000);
    expect(said()).toMatchObject({ message: "Moved clip", undo });
    dismiss();
    act(() => void vi.advanceTimersByTime(2000));
    expect(said()?.message).toBe("Audio error.");
  });

  it("waits for an outcome such as the freed space to be read", () => {
    show("bar", "phone");
    act(() => useDawStore.getState().announceStatus("Freed 2.0 GB."));
    fail(RELEASED_AUDIO_ASK_HOST);
    expect(said()?.message).toBe("Freed 2.0 GB.");
    dismiss();
    act(() => void vi.advanceTimersByTime(2000));
    expect(said()?.message).toBe(RELEASED_AUDIO_ASK_HOST);
  });

  it("is said once, however often the player opens and closes", () => {
    const { rerender } = show("bar", "phone");
    fail(RELEASED_AUDIO_ASK_HOST);
    dismiss();
    for (const form of ["expanded", "bar", "expanded", "bar"] as const) {
      rerender({ form });
      act(() => void vi.advanceTimersByTime(2000));
    }
    expect(said()).toBeNull();
  });

  it.each([
    ["bar", "desktop"],
    ["expanded", "phone"],
  ] as const)("is left to the pill in the %s player on %s", (form, shell) => {
    show(form, shell);
    fail(RELEASED_AUDIO_ASK_HOST);
    expect(said()).toBeNull();
  });

  it("says nothing of a mix that is not there yet, which has a pill of its own", () => {
    show("bar", "phone");
    fail(NO_PREVIEW_ERROR);
    expect(said()).toBeNull();
    fail(RECONNECT_FOR_SAVED_AUDIO);
    expect(said()?.message).toBe("Reconnect for audio.");
  });
});

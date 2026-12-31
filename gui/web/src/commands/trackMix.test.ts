import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { refreshDocumentDisplay } from "../document/applyDocumentUpdate";
import { documentAuthority } from "../document/authorityState";
import {
  beginDocumentDraft,
  clearPreviewDraft,
  finishDocumentDraft,
  setPreviewDraft,
} from "../document/pendingDrafts";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { at, first as firstItem } from "../test/at";
import { deferred } from "../test/deferred";
import {
  COMMENTER_CAPABILITIES,
  minimalProject,
  sampleTrack,
} from "../test/fixtures";
import { DocumentCommand } from "../types/documentCommands.generated";
import type { TrackView } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import { runAndAnnounceRefusal } from "./refusal";
import {
  _resetMixLanesForTests,
  flushPendingMix,
  hasPendingMixEdit,
  registerTrackMixCommands,
  SAVED_MUTE_READ_ONLY,
  subscribeMixLanes,
  VOLUME_SAVE_DELAY_MS,
} from "./trackMix";

vi.mock("../api", () => ({
  setTrackFaderCommand: vi.fn(async () => ({})),
  setTrackMuteCommand: vi.fn(async () => ({})),
}));

function hostTrack(): TrackView | undefined {
  return useDawStore.getState().project?.tracks.find((t) => t.id === "host");
}

/** Sends that wait for the test to settle them, in call order. */
function heldSend() {
  const held: Array<ReturnType<typeof deferred<Record<string, unknown>>>> = [];
  const impl = () => {
    const pending = deferred<Record<string, unknown>>();
    held.push(pending);
    return pending.promise;
  };
  return { held, impl };
}

describe("track mix commands (#386)", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    clearRegisteredCommands();
    registerTrackMixCommands();
    vi.mocked(api.setTrackFaderCommand).mockReset();
    vi.mocked(api.setTrackFaderCommand).mockResolvedValue({});
    vi.mocked(api.setTrackMuteCommand).mockReset();
    vi.mocked(api.setTrackMuteCommand).mockResolvedValue({});
    documentAuthority.path = "/tmp/ep";
    documentAuthority.project = minimalProject({
      tracks: [sampleTrack({ id: "host", gain_db: -2 })],
    });
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      shareCapabilities: null,
      project: minimalProject({
        tracks: [sampleTrack({ id: "host", gain_db: -2 })],
      }),
      selection: { kind: "track", trackId: "host" },
      viewerMute: {},
      statusAnnouncement: "",
      feedbackToast: null,
    });
  });

  afterEach(async () => {
    await vi.runAllTimersAsync();
    _resetMixLanesForTests();
    vi.useRealTimers();
  });

  /** Replace the host track as a server snapshot would. */
  function serverSends(fields: Partial<TrackView>): void {
    const project = documentAuthority.project;
    if (project) {
      documentAuthority.project = {
        ...project,
        tracks: [{ ...firstItem(project.tracks), ...fields }],
      };
      refreshDocumentDisplay();
    }
  }

  it("shows each volume step at once and saves only the last", async () => {
    const steps = [-3, -3.5, 40].map((db) =>
      execute("track.setVolume", { db }),
    );
    expect(hostTrack()?.fader_db).toBe(12);
    expect(api.setTrackFaderCommand).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    expect(api.setTrackFaderCommand).toHaveBeenCalledTimes(1);
    expect(api.setTrackFaderCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "host",
      12,
    );
    for (const result of await Promise.all(steps)) {
      expect(result.status).toBe("ok");
    }
  });

  it("reports a mix change as pending from the click until it is saved", async () => {
    const changes = vi.fn();
    const stop = subscribeMixLanes(changes);
    expect(hasPendingMixEdit()).toBe(false);
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackMuteCommand).mockImplementation(impl);
    const run = execute("track.muteToggle");
    expect(hasPendingMixEdit()).toBe(true);
    await vi.waitFor(() => expect(held).toHaveLength(1));
    expect(hasPendingMixEdit()).toBe(true);
    firstItem(held).resolve({});
    await run;
    expect(hasPendingMixEdit()).toBe(false);
    expect(changes).toHaveBeenCalled();
    stop();
  });

  it("reports a volume change as pending while it waits to be sent", async () => {
    const run = execute("track.setVolume", { db: -3.5 });
    expect(hasPendingMixEdit()).toBe(true);
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    await run;
    expect(hasPendingMixEdit()).toBe(false);
  });

  it("keeps one mute in flight and sends the newest after it", async () => {
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackMuteCommand).mockImplementation(impl);
    const first = execute("track.muteToggle");
    await vi.waitFor(() => expect(held).toHaveLength(1));
    const second = execute("track.muteToggle");
    expect(hostTrack()?.muted).toBe(false);
    expect(api.setTrackMuteCommand).toHaveBeenCalledTimes(1);

    firstItem(held).resolve({});
    await vi.waitFor(() => expect(held).toHaveLength(2));
    at(held, 1).resolve({});
    await Promise.all([first, second]);
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls).toEqual([
      ["/tmp/ep", "host", true],
      ["/tmp/ep", "host", false],
    ]);
  });

  it("keeps showing a newer value when an older reply lands", async () => {
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackMuteCommand).mockImplementation(async (...args) => {
      const reply = impl();
      // The server's reply carries the value it saved.
      const project = useDawStore.getState().project;
      await reply;
      if (project) {
        useDawStore.getState().setProject({
          ...project,
          tracks: [{ ...firstItem(project.tracks), muted: args[2] }],
        });
      }
      return {};
    });
    void execute("track.muteToggle");
    await vi.waitFor(() => expect(held).toHaveLength(1));
    void execute("track.muteToggle");
    firstItem(held).resolve({});
    await vi.waitFor(() => expect(held).toHaveLength(2));
    expect(hostTrack()?.muted).toBe(false);
    at(held, 1).resolve({});
  });

  it("reverts only the failed field to its saved value", async () => {
    vi.mocked(api.setTrackFaderCommand).mockRejectedValue(new Error("nope"));
    vi.mocked(api.setTrackMuteCommand).mockImplementation(async () => {
      serverSends({ muted: true });
      return {};
    });
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    const pending = runAndAnnounceRefusal(() =>
      execute("track.setVolume", { db: -6 }),
    );
    await execute("track.muteToggle");
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    const result = await pending;
    expect(result).toEqual({
      status: "disabled",
      reason: "nope",
      told: true,
    });
    expect(announced).toHaveBeenNthCalledWith(1, "host muted in the mix.", {
      toast: false,
    });
    expect(announced).toHaveBeenNthCalledWith(2, "Mix change failed: nope", {
      tone: "error",
    });
    expect(announced).toHaveBeenCalledTimes(2);
    expect(hostTrack()).toMatchObject({ fader_db: 0, muted: true });
    expect(useDawStore.getState().statusAnnouncement).toContain("nope");
  });

  it("preserves the failed mute context with one announcement", async () => {
    vi.mocked(api.setTrackMuteCommand).mockRejectedValueOnce(
      new Error("offline"),
    );
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    const result = await runAndAnnounceRefusal(() =>
      execute("track.muteToggle"),
    );
    expect(result).toEqual({
      status: "disabled",
      reason: "offline",
      told: true,
    });
    expect(announced).toHaveBeenCalledTimes(1);
    expect(announced).toHaveBeenCalledWith("Mix change failed: offline", {
      tone: "error",
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Mix change failed: offline",
    );
  });

  it("doesn't revert a failed step that a newer one replaced", async () => {
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackFaderCommand).mockImplementation(impl);
    void execute("track.setVolume", { db: -3 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    expect(held).toHaveLength(1);
    void execute("track.setVolume", { db: -6 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    firstItem(held).reject(new Error("rate limited"));
    await vi.waitFor(() => expect(held).toHaveLength(2));
    expect(hostTrack()?.fader_db).toBe(-6);
    at(held, 1).resolve({});
  });

  it("keeps an unsaved value shown over another reply", async () => {
    const pending = execute("track.setVolume", { db: -6 });
    serverSends({ fader_db: 0 });
    expect(hostTrack()?.fader_db).toBe(-6);
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    await pending;
    serverSends({ fader_db: 0 });
    expect(hostTrack()?.fader_db).toBe(0);
  });

  it("keeps a host-queued value shown through its command draft", async () => {
    vi.mocked(api.setTrackMuteCommand).mockImplementation(async () => {
      beginDocumentDraft("queued-mute", DocumentCommand.SetTrackMute, {
        track_id: "host",
        muted: true,
      });
      return { queued: true };
    });
    await execute("track.muteToggle");
    serverSends({ muted: false });
    expect(hostTrack()?.muted).toBe(true);
    finishDocumentDraft("queued-mute");
    await trackEditSave("/tmp/ep", Promise.resolve());
    await vi.advanceTimersByTimeAsync(0);
    serverSends({ muted: false });
    expect(hostTrack()?.muted).toBe(false);
  });

  it("stops overlaying a settled lane on later snapshots", async () => {
    await execute("track.muteToggle");
    serverSends({ muted: true });
    serverSends({ muted: false });
    expect(hostTrack()?.muted).toBe(false);
  });

  it("keeps a host-queued mix change pending until its replay has run", async () => {
    vi.mocked(api.setTrackMuteCommand).mockResolvedValue({ queued: true });
    await execute("track.muteToggle");
    expect(hasPendingMixEdit()).toBe(true);
    let finish: () => void = () => {};
    const replay = trackEditSave(
      "/tmp/ep",
      new Promise<void>((resolve) => {
        finish = resolve;
      }),
    );
    expect(hasPendingMixEdit()).toBe(true);
    finish();
    await replay;
    await vi.advanceTimersByTimeAsync(0);
    expect(hasPendingMixEdit()).toBe(false);
  });

  it("sends a change back to the saved value while the first is host-queued", async () => {
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackMuteCommand).mockImplementation(impl);
    const first = execute("track.muteToggle");
    await vi.waitFor(() => expect(held).toHaveLength(1));
    const second = execute("track.muteToggle");
    firstItem(held).resolve({ queued: true });
    await vi.waitFor(() => expect(held).toHaveLength(2));
    at(held, 1).resolve({});
    await Promise.all([first, second]);
    expect(vi.mocked(api.setTrackMuteCommand).mock.calls).toEqual([
      ["/tmp/ep", "host", true],
      ["/tmp/ep", "host", false],
    ]);
  });

  it("shows a newer server value after a failed send", async () => {
    const { held, impl } = heldSend();
    vi.mocked(api.setTrackFaderCommand).mockImplementation(impl);
    void execute("track.setVolume", { db: -6 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    serverSends({ fader_db: -9 });
    firstItem(held).reject(new Error("nope"));
    await vi.waitFor(() => expect(hostTrack()?.fader_db).toBe(-9));
  });

  it("rejects a change the draft table has no room for and keeps sending later ones", async () => {
    const filler = Symbol("filler");
    for (let i = 0; i < 256; i++) {
      setPreviewDraft(`filler:${i}`, filler, (project) => project);
    }
    await expect(execute("track.setVolume", { db: -6 })).rejects.toThrow();
    for (let i = 0; i < 256; i++) {
      clearPreviewDraft(`filler:${i}`, filler);
    }
    const pending = execute("track.setVolume", { db: -3 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    expect((await pending).status).toBe("ok");
    expect(api.setTrackFaderCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "host",
      -3,
    );
  });

  it("marks the premix behind as soon as the mix changes", async () => {
    const project = useDawStore.getState().project;
    if (project) {
      useDawStore.getState().setProject({
        ...project,
        render_status: {
          ...project.render_status,
          premix: { exists: true, stale_vs_mix: false },
        },
      });
    }
    void execute("track.setVolume", { db: -6 });
    expect(
      useDawStore.getState().project?.render_status.premix.stale_vs_mix,
    ).toBe(true);
  });

  it("sends a waiting volume at once when flushed, before an undo", async () => {
    const pending = execute("track.setVolume", { db: -6 });
    const flushed = flushPendingMix();
    await flushed;
    expect(api.setTrackFaderCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "host",
      -6,
    );
    expect((await pending).status).toBe("ok");
  });

  it("saves nothing when a burst ends where it began", async () => {
    void execute("track.setVolume", { db: -3 });
    void execute("track.setVolume", { db: 0 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    expect(api.setTrackFaderCommand).not.toHaveBeenCalled();
  });

  it("refuses volume changes from guests without edit", async () => {
    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    const result = await execute("track.setVolume", { db: -6 });
    expect(result.status).toBe("disabled");
    expect(api.setTrackFaderCommand).not.toHaveBeenCalled();
    expect(hostTrack()?.fader_db).toBe(0);
  });

  it("lets edit guests save volume and mute", async () => {
    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: ["view", "edit"],
    });
    const volume = execute("track.setVolume", { db: 1.5 });
    await vi.advanceTimersByTimeAsync(VOLUME_SAVE_DELAY_MS);
    expect((await volume).status).toBe("ok");
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(api.setTrackMuteCommand).toHaveBeenCalledWith(
      "share:tok",
      "host",
      true,
    );
    expect(hostTrack()).toMatchObject({ fader_db: 1.5, muted: true });
  });

  it("clears a leftover listen-only mute and unmutes in one press", async () => {
    useDawStore.setState({
      viewerMute: { host: true },
      project: minimalProject({
        tracks: [sampleTrack({ id: "host", muted: true })],
      }),
    });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().viewerMute.host).toBe(false);
    expect(api.setTrackMuteCommand).toHaveBeenCalledWith(
      "/tmp/ep",
      "host",
      false,
    );
  });

  it("clears an editor's leftover listen-only mute before the saved one", async () => {
    useDawStore.setState({ viewerMute: { host: true } });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().viewerMute.host).toBe(false);
    expect(api.setTrackMuteCommand).not.toHaveBeenCalled();
    expect(hostTrack()?.muted).toBe(false);
  });

  it("announces mix mute and unmute in the live region without raising a toast", async () => {
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(announced).toHaveBeenCalledWith("host muted in the mix.", {
      toast: false,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "host muted in the mix.",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();

    serverSends({ muted: true });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "host unmuted in the mix.",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("announces listen-only mute toggles for viewers and leftover listen unmutes for editors", async () => {
    useDawStore.setState({ viewerMute: { host: true } });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "host unmuted for you only.",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();

    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "host muted for you only.",
    );
    expect((await execute("track.muteToggle")).status).toBe("ok");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "host unmuted for you only.",
    );
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  describe("with several tracks selected", () => {
    const three = (mutes: Partial<Record<string, boolean>> = {}) => {
      const project = minimalProject({
        tracks: ["host", "ann", "ben"].map((id) =>
          sampleTrack({ id, muted: mutes[id] ?? false }),
        ),
      });
      documentAuthority.project = project;
      useDawStore.setState({
        project,
        selection: {
          kind: "track",
          trackId: "ann",
          trackIds: ["host", "ann", "ben"],
        },
      });
    };
    const muted = () =>
      useDawStore.getState().project?.tracks.map((t) => t.muted === true);

    it("mutes all of them in one command while any plays, then unmutes all", async () => {
      three({ ann: true });
      expect((await execute("track.muteToggle")).status).toBe("ok");
      expect(vi.mocked(api.setTrackMuteCommand).mock.calls).toEqual([
        ["/tmp/ep", "host", true, ["ben"]],
      ]);
      expect(muted()).toEqual([true, true, true]);
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "3 tracks muted in the mix.",
      );

      three({ host: true, ann: true, ben: true });
      expect((await execute("track.muteToggle")).status).toBe("ok");
      expect(vi.mocked(api.setTrackMuteCommand).mock.lastCall).toEqual([
        "/tmp/ep",
        "host",
        false,
        ["ann", "ben"],
      ]);
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "3 tracks unmuted in the mix.",
      );
    });

    it("acts on one track for its own button, and on none but the first of a range", async () => {
      three();
      await execute("track.muteToggle", { trackId: "ben" });
      expect(muted()).toEqual([false, false, true]);
      useDawStore.setState({
        selection: {
          kind: "range",
          target: {
            intervals: [{ start: 0, end: 1 }],
            track_ids: ["host", "ann"],
          },
        } as never,
      });
      await execute("track.muteToggle");
      expect(muted()).toEqual([true, false, true]);
    });

    it("sends a track that was pressed again while the others were being saved", async () => {
      three();
      const { held, impl } = heldSend();
      vi.mocked(api.setTrackMuteCommand).mockImplementation(impl);
      const all = execute("track.muteToggle");
      await vi.advanceTimersByTimeAsync(0);
      expect(muted()).toEqual([true, true, true]);
      const back = execute("track.muteToggle", { trackId: "ben" });
      await vi.advanceTimersByTimeAsync(0);
      expect(muted()).toEqual([true, true, false]);
      firstItem(held).resolve({});
      expect((await all).status).toBe("ok");
      await vi.advanceTimersByTimeAsync(0);
      expect(vi.mocked(api.setTrackMuteCommand).mock.lastCall).toEqual([
        "/tmp/ep",
        "ben",
        false,
      ]);
      at(held, 1).resolve({});
      expect((await back).status).toBe("ok");
      expect(muted()).toEqual([true, true, false]);
      expect(hasPendingMixEdit()).toBe(false);
    });

    it("puts all of them back when the save fails, and says so once", async () => {
      three();
      vi.mocked(api.setTrackMuteCommand).mockRejectedValueOnce(
        new Error("offline"),
      );
      const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
      expect((await execute("track.muteToggle")).status).toBe("disabled");
      expect(muted()).toEqual([false, false, false]);
      expect(announced).toHaveBeenCalledTimes(1);
    });

    it("mutes only what plays in the mix for a guest who can't edit it", async () => {
      three({ ann: true });
      useDawStore.setState({
        projectPath: "share:tok",
        shareCapabilities: COMMENTER_CAPABILITIES,
      });
      await execute("track.muteToggle");
      expect(useDawStore.getState().viewerMute).toEqual({
        host: true,
        ben: true,
      });
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "2 tracks muted for you only.",
      );
      expect(api.setTrackMuteCommand).not.toHaveBeenCalled();
    });
  });

  it("tells a guest why they can't unmute a saved mute", async () => {
    useDawStore.setState({
      projectPath: "share:tok",
      shareCapabilities: ["view"],
      project: minimalProject({
        tracks: [sampleTrack({ id: "host", muted: true })],
      }),
    });
    const announced = vi.spyOn(useDawStore.getState(), "announceStatus");
    const result = await runAndAnnounceRefusal(() =>
      execute("track.muteToggle"),
    );
    expect(result).toEqual({
      status: "disabled",
      reason: SAVED_MUTE_READ_ONLY,
      told: true,
    });
    expect(announced).toHaveBeenCalledTimes(1);
    expect(announced).toHaveBeenCalledWith(SAVED_MUTE_READ_ONLY, {
      tone: "error",
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      SAVED_MUTE_READ_ONLY,
    );
    expect(useDawStore.getState().viewerMute.host).toBeFalsy();
  });

  it("rejects a volume that isn't a number", async () => {
    const result = await execute("track.setVolume", { db: "loud" });
    expect(result.status).toBe("disabled");
    expect(api.setTrackFaderCommand).not.toHaveBeenCalled();
  });
});

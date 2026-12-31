import { beforeEach, describe, expect, it, vi } from "vitest";
import * as transport from "../api/documentTransport";
import { shareProjectKey } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

describe("solo commands", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore.setState({
      projectPath: "/tmp/ep",
      guestMode: null,
      project: minimalProject({
        tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      }),
      soloTracks: {},
      statusAnnouncement: "",
      feedbackToast: null,
    });
  });

  const announced = () => useDawStore.getState().statusAnnouncement;

  it("announces when solo turns on and when the last solo turns off", async () => {
    await execute("track.soloToggle", { trackId: "host" });
    expect(announced()).toBe("Solo on. Other tracks are silent for you only.");

    useDawStore.setState({ statusAnnouncement: "" });
    await execute("track.soloToggle", { trackId: "guest" });
    expect(announced()).toBe("");

    await execute("track.soloToggle", { trackId: "host" });
    expect(announced()).toBe("");
    await execute("track.soloToggle", { trackId: "guest" });
    expect(announced()).toBe("Solo off. Every track plays again.");
    expect(useDawStore.getState().soloTracks).toEqual({
      host: false,
      guest: false,
    });
  });

  it("adds to the person's own solo while an assistant plays another track", async () => {
    const mine = {
      auditionMode: "mix",
      editedAudition: "mix",
      viewerMute: {},
    } as const;
    const solo = { guest: true };
    useDawStore.setState({
      ...mine,
      isPlaying: true,
      soloTracks: solo,
      agentAudition: {
        before: { ...mine, soloTracks: {} },
        during: { ...mine, soloTracks: solo },
        untilSec: 8,
      },
    });
    await execute("track.soloToggle", { trackId: "host" });
    useDawStore.getState().setIsPlaying(false);
    expect(useDawStore.getState().soloTracks).toEqual({ host: true });
  });

  it("solos every selected track, then none of them", async () => {
    useDawStore.setState({
      soloTracks: { host: true },
      selection: {
        kind: "track",
        trackId: "guest",
        trackIds: ["host", "guest"],
      },
    });
    await execute("track.soloToggle");
    expect(useDawStore.getState().soloTracks).toEqual({
      host: true,
      guest: true,
    });
    expect(announced()).toBe(
      "2 tracks soloed. Other tracks are silent for you only.",
    );
    await execute("track.soloToggle");
    expect(announced()).toBe("Solo off. Every track plays again.");
  });

  it("clears every solo in one step and announces it", async () => {
    useDawStore.setState({ soloTracks: { host: true, guest: true } });
    expect(await execute("track.clearSolo")).toEqual({ status: "ok" });
    expect(useDawStore.getState().soloTracks).toEqual({});
    expect(announced()).toBe("Solo off. Every track plays again.");
  });

  it("says solo on and off without a toast for the host", async () => {
    await execute("track.soloToggle", { trackId: "host" });
    expect(useDawStore.getState().feedbackToast).toBeNull();
    await execute("track.soloToggle", { trackId: "host" });
    expect(useDawStore.getState().feedbackToast).toBeNull();
    await execute("track.soloToggle", { trackId: "host" });
    await execute("track.clearSolo");
    expect(announced()).toBe("Solo off. Every track plays again.");
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("toasts solo on and off for a share-link editor, who has no solo pill", async () => {
    useDawStore.setState({
      projectPath: shareProjectKey("token"),
      guestMode: "edit",
    });
    const toasted = () => useDawStore.getState().feedbackToast?.message;

    await execute("track.soloToggle", { trackId: "host" });
    expect(toasted()).toBe("Solo on. Other tracks are silent for you only.");
    await execute("track.soloToggle", { trackId: "host" });
    expect(toasted()).toBe("Solo off. Every track plays again.");

    await execute("track.soloToggle", { trackId: "host" });
    useDawStore.setState({ feedbackToast: null });
    await execute("track.clearSolo");
    expect(toasted()).toBe("Solo off. Every track plays again.");
  });

  it("does not call the render API when solo toggles", async () => {
    const hostFetch = vi
      .spyOn(transport, "hostFetch")
      .mockResolvedValue(new Response("{}"));
    await execute("track.soloToggle", { trackId: "host" });
    const renderCalls = hostFetch.mock.calls.filter(([path]) =>
      String(path).includes("render-preview"),
    );
    expect(renderCalls).toHaveLength(0);
    hostFetch.mockRestore();
  });

  it("explains why Clear solo does nothing when no track is soloed", async () => {
    useDawStore.setState({ soloTracks: { host: false } });
    expect(await execute("track.clearSolo", {}, { skipWhen: true })).toEqual({
      status: "disabled",
      reason: "No track is soloed",
    });
    expect(announced()).toBe("");
  });
});

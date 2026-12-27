import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { refreshDocumentDisplay } from "../../../document/applyDocumentUpdate";
import {
  beginDocumentDraft,
  finishDocumentDraft,
} from "../../../document/pendingDrafts";
import { useDawStore } from "../../../state/dawStore";
import { applyServerSnapshot } from "../../../test/applyServerSnapshot";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import * as scriptModelModule from "./scriptModel";
import { useScriptModel } from "./useScriptModel";

const mounted = () => renderHook(() => useScriptModel());

const markedIn = (result: { current: ReturnType<typeof useScriptModel> }) =>
  result.current.model.turns
    .filter((turn) => turn.trackMuted)
    .map((turn) => turn.speakerId);

const setTracks = (muted: Record<string, boolean>) =>
  useDawStore.setState((state) => ({
    project: state.project
      ? {
          ...state.project,
          tracks: state.project.tracks.map((track) => ({
            ...track,
            muted: muted[track.id] === true,
          })),
        }
      : null,
  }));

beforeEach(() => {
  seedScript({
    utterances: [
      scriptUtterance("host", "Maya", [scriptWord("hello", 0, 1)]),
      scriptUtterance("guest", "Anneke", [scriptWord("there", 2, 3)]),
    ],
  });
  useDawStore.setState({ viewerMute: {}, soloTracks: {} });
});

describe("useScriptModel track mute", () => {
  it("updates a shown Script when a saved mute is set and undone", () => {
    const { result } = mounted();
    expect(markedIn(result)).toEqual([]);
    act(() => setTracks({ guest: true }));
    expect(markedIn(result)).toEqual(["guest"]);
    act(() => setTracks({}));
    expect(markedIn(result)).toEqual([]);
  });

  it("marks a saved mute without building the model again", () => {
    const { result } = mounted();
    const build = vi.spyOn(scriptModelModule, "buildScriptBase");
    const layer = vi.spyOn(scriptModelModule, "withSuggestions");
    try {
      act(() => setTracks({ guest: true }));
      expect(markedIn(result)).toEqual(["guest"]);
      expect(build).not.toHaveBeenCalled();
      expect(layer).not.toHaveBeenCalled();
    } finally {
      build.mockRestore();
      layer.mockRestore();
    }
  });

  it("updates a shown Script for a listen mute and not for a solo", () => {
    const { result } = mounted();
    act(() => useDawStore.setState({ viewerMute: { host: true } }));
    expect(markedIn(result)).toEqual(["host"]);
    act(() =>
      useDawStore.setState({ viewerMute: {}, soloTracks: { host: true } }),
    );
    expect(markedIn(result)).toEqual([]);
  });

  it("marks a track while its mute is a pending draft and drops it when the draft ends", () => {
    const project = useDawStore.getState().project;
    if (project) applyServerSnapshot({ server_seq: 1, project });
    const { result } = mounted();
    beginDocumentDraft("m1", "SetTrackMute", { track_id: "host", muted: true });
    act(() => refreshDocumentDisplay());
    expect(markedIn(result)).toEqual(["host"]);
    act(() => refreshDocumentDisplay());
    expect(markedIn(result)).toEqual(["host"]);
    finishDocumentDraft("m1");
    act(() => refreshDocumentDisplay());
    expect(markedIn(result)).toEqual([]);
  });

  it("keeps the mark when only a fader changes", () => {
    act(() => setTracks({ guest: true }));
    const { result } = mounted();
    act(() =>
      useDawStore.setState((state) => ({
        project: state.project
          ? {
              ...state.project,
              tracks: state.project.tracks.map((track) => ({
                ...track,
                gain_db: -3,
              })),
            }
          : null,
      })),
    );
    expect(markedIn(result)).toEqual(["guest"]);
  });
});

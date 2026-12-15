import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import {
  seedScript,
  setTranscriptLoading,
  transcribeRun,
} from "../../../test/scriptHostKit";
import { useScriptStatus } from "./useScriptStatus";

const status = (hasWords: boolean, onTranscribe?: () => void) =>
  renderHook(() => useScriptStatus(hasWords, onTranscribe));

beforeEach(() => seedScript());

describe("useScriptStatus", () => {
  it("is ready with words and empty without, carrying Transcribe", () => {
    const onTranscribe = vi.fn();
    expect(status(true).result.current).toEqual({ kind: "ready" });
    const empty = status(false, onTranscribe).result.current;
    expect(empty.kind).toBe("empty");
    expect(empty.kind === "empty" && empty.onTranscribe).toBe(onTranscribe);
  });

  it("is loading while the words hydrate, even with a live run", () => {
    setTranscriptLoading(true);
    useDawStore.setState({ pipelineJob: transcribeRun() });
    expect(status(true).result.current).toEqual({ kind: "loading" });
  });

  it("is transcribing, with no progress number, over existing words", () => {
    useDawStore.setState({ pipelineJob: transcribeRun() });
    expect(status(true).result.current).toEqual({ kind: "transcribing" });
  });

  it("carries the fraction of the tracks transcribed so far", () => {
    useDawStore.setState({
      pipelineJob: transcribeRun({
        step_progress: {
          step: "transcribe_tracks",
          unit: "tracks",
          current: 1,
          total: 2,
          fraction: 0.5,
          eta_sec: null,
        },
      }),
    });
    expect(status(true).result.current).toEqual({
      kind: "transcribing",
      progress: 0.5,
    });
  });

  it("is ready once transcribe_tracks is ok although later steps still run", () => {
    useDawStore.setState({
      pipelineJob: transcribeRun({
        steps: [
          { name: "ingest_tracks", status: "ok", elapsed_sec: 1, error: null },
          {
            name: "transcribe_tracks",
            status: "ok",
            elapsed_sec: 90,
            error: null,
          },
          {
            name: "align_tracks",
            status: "running",
            elapsed_sec: 3,
            error: null,
          },
        ],
      }),
    });
    expect(status(true).result.current).toEqual({ kind: "ready" });
  });

  it("follows the run to its end", () => {
    useDawStore.setState({ pipelineJob: transcribeRun() });
    const { result } = status(true);
    expect(result.current.kind).toBe("transcribing");
    act(() =>
      useDawStore.setState({ pipelineJob: transcribeRun({ status: "ok" }) }),
    );
    expect(result.current).toEqual({ kind: "ready" });
  });
});

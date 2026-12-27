import { parse } from "@babel/parser";
import * as t from "@babel/types";
import { act, fireEvent, render, renderHook } from "@testing-library/react";
import {
  StrictMode,
  Suspense,
  startTransition,
  useLayoutEffect,
  useState,
} from "react";
import { describe, expect, it, vi } from "vitest";
import { sourceFiles } from "../test/sourceFiles";
import {
  findStableCallbackRenderCalls,
  type SourceInput,
} from "../test/stableCallbackGovernance";
import { useStableCallback } from "./useStableCallback";

type FileMutation = {
  source: SourceInput;
  callbacks: string[];
  expected: Array<{
    file: string;
    line: number;
    column: number;
    callback: string;
  }>;
};

let pristineScan:
  | { stable: readonly SourceInput[]; sources: readonly SourceInput[] }
  | undefined;

function pristineProduction() {
  if (pristineScan) return pristineScan;
  const sources = Object.freeze(
    [...sourceFiles()]
      .filter(
        ({ rel }) =>
          !rel.includes(".test.") &&
          !rel.startsWith("test/") &&
          !rel.includes(".stories."),
      )
      .map(({ rel, text }) => Object.freeze({ rel, text })),
  );
  pristineScan = {
    sources,
    stable: Object.freeze(
      sources.filter(({ text }) => text.includes("useStableCallback")),
    ),
  };
  return pristineScan;
}

function stableDeclarationMutation(source: SourceInput): FileMutation | null {
  const ast = parse(source.text, {
    sourceType: "unambiguous",
    plugins: ["typescript", "jsx"],
  });
  const insertions: Array<{ end: number; callback: string; line: number }> = [];
  t.traverseFast(ast, (node) => {
    if (!t.isVariableDeclaration(node) || node.end == null) return;
    const end = node.end;
    for (const { id, init } of node.declarations) {
      if (
        t.isIdentifier(id) &&
        t.isCallExpression(init) &&
        t.isIdentifier(init.callee, { name: "useStableCallback" })
      ) {
        insertions.push({
          end,
          callback: id.name,
          line: source.text.slice(0, end).split("\n").length + 1,
        });
      }
    }
  });
  if (insertions.length === 0) return null;
  insertions.sort((a, b) => a.end - b.end);
  let text = source.text;
  for (const { end, callback } of [...insertions].reverse()) {
    text = `${text.slice(0, end)}\n    ${callback}();${text.slice(end)}`;
  }
  return {
    source: { rel: source.rel, text },
    callbacks: insertions.map(({ callback }) => callback),
    expected: insertions.map(({ callback, line }, earlier) => ({
      file: source.rel,
      line: line + earlier,
      column: 5,
      callback,
    })),
  };
}

describe("useStableCallback", () => {
  it("keeps one identity across renders", () => {
    const { result, rerender } = renderHook(
      ({ n }) => useStableCallback(() => n),
      { initialProps: { n: 1 } },
    );
    const first = result.current;
    rerender({ n: 2 });
    expect(result.current).toBe(first);
  });

  it("calls the latest function with its arguments", () => {
    const a = vi.fn((x: number) => x + 1);
    const b = vi.fn((x: number) => x + 2);
    const { result, rerender } = renderHook(({ fn }) => useStableCallback(fn), {
      initialProps: { fn: a },
    });
    rerender({ fn: b });
    expect(result.current(1)).toBe(3);
    expect(a).not.toHaveBeenCalled();
    expect(b).toHaveBeenCalledWith(1);
  });

  it("is current in a child's layout effect of the same commit", () => {
    const seen: string[] = [];
    function Child({ onMount }: { onMount: () => void }) {
      useLayoutEffect(() => {
        onMount();
      });
      return null;
    }
    function Parent({ label }: { label: string }) {
      const cb = useStableCallback(() => seen.push(label));
      return <Child onMount={cb} />;
    }
    const { rerender } = render(<Parent label="a" />);
    rerender(<Parent label="b" />);
    expect(seen).toEqual(["a", "b"]);
  });

  it("keeps the committed callback current in StrictMode child layout effects", () => {
    const seen: string[] = [];
    function Child({ onCommit }: { onCommit: () => void }) {
      useLayoutEffect(() => {
        onCommit();
      });
      return null;
    }
    function Parent({ value }: { value: string }) {
      const callback = useStableCallback(() => seen.push(value));
      return <Child onCommit={callback} />;
    }

    const { rerender } = render(
      <StrictMode>
        <Parent value="first" />
      </StrictMode>,
    );
    expect(seen.at(-1)).toBe("first");
    rerender(
      <StrictMode>
        <Parent value="committed" />
      </StrictMode>,
    );
    expect(seen.at(-1)).toBe("committed");
  });

  it("keeps the last committed callback callable after a same-state update", () => {
    const seen: Array<{ value: number; generation: number }> = [];
    const committed: number[] = [];
    let renders = 0;
    function Probe() {
      const [value, setValue] = useState(0);
      const generation = ++renders;
      const callback = useStableCallback(() => ({ value, generation }));
      useLayoutEffect(() => {
        committed.push(generation);
      });
      return (
        <>
          <button onClick={() => setValue(1)} type="button">
            update
          </button>
          <button
            onClick={() => {
              seen.push(callback());
            }}
            type="button"
          >
            read
          </button>
        </>
      );
    }

    const { getByRole } = render(<Probe />);
    fireEvent.click(getByRole("button", { name: "update" }));
    const committedGeneration = committed.at(-1);
    const rendersBeforeBailout = renders;
    fireEvent.click(getByRole("button", { name: "update" }));
    expect(renders).toBeGreaterThan(rendersBeforeBailout);
    expect(committed).toEqual([1, committedGeneration]);
    fireEvent.click(getByRole("button", { name: "read" }));
    expect(seen).toEqual([{ value: 1, generation: committedGeneration }]);
  });

  it("retains the committed callback during a suspended transition and updates it on commit", async () => {
    const attempts: Array<{ value: number; callback: () => number }> = [];
    const commits: Array<{ value: number; callback: () => number }> = [];
    const seen: number[] = [];
    let ready = false;
    let release: (() => void) | undefined;
    const pending = new Promise<void>((resolve) => {
      release = resolve;
    });
    function Probe({ value }: { value: number }) {
      const callback = useStableCallback(() => value);
      attempts.push({ value, callback });
      useLayoutEffect(() => {
        commits.push({ value, callback });
      });
      if (value === 1 && !ready) throw pending;
      return (
        <button type="button" onClick={() => seen.push(callback())}>
          read {value}
        </button>
      );
    }
    function Parent() {
      const [value, setValue] = useState(0);
      return (
        <>
          <button
            type="button"
            onClick={() => startTransition(() => setValue(1))}
          >
            update
          </button>
          <Suspense fallback={<p>loading</p>}>
            <Probe value={value} />
          </Suspense>
        </>
      );
    }
    const { getByRole, queryByText } = render(<Parent />);
    const initial = commits[0]?.callback;
    expect(initial?.()).toBe(0);
    await act(async () => {
      fireEvent.click(getByRole("button", { name: "update" }));
    });
    expect(attempts.some(({ value }) => value === 1)).toBe(true);
    expect(attempts.every(({ callback }) => callback === initial)).toBe(true);
    expect(commits.map(({ value }) => value)).toEqual([0]);
    expect(queryByText("loading")).toBeNull();
    fireEvent.click(getByRole("button", { name: "read 0" }));
    expect(seen).toEqual([0]);
    expect(initial?.()).toBe(0);
    await act(async () => {
      ready = true;
      release?.();
      await pending;
    });
    expect(commits.map(({ value }) => value)).toEqual([0, 1]);
    expect(commits[1]?.callback).toBe(initial);
    fireEvent.click(getByRole("button", { name: "read 1" }));
    expect(seen).toEqual([0, 1]);
    expect(initial?.()).toBe(1);
  });
});

describe("stable callback source governance", () => {
  it.each([
    {
      name: "owner evaluation",
      text: `import { useStableCallback as stable } from "./useStableCallback";\nfunction Probe() {\n  const read = stable(() => 1);\n  return read();\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 4, column: 10, callback: "read" },
      ],
    },
    {
      name: "eager JSX argument",
      text: `import { useStableCallback } from "./useStableCallback";\nfunction Probe() {\n  const read = useStableCallback(() => 1);\n  return <Child value={read()} />;\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 4, column: 24, callback: "read" },
      ],
    },
    {
      name: "optional call and call/apply",
      text: `import * as stable from "./useStableCallback";\nfunction Probe() {\n  const read = stable.useStableCallback(() => 1);\n  read?.();\n  read.call(null);\n  read.apply(null, []);\n  read["call"](null);\n  return null;\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 4, column: 3, callback: "read" },
        { file: "utils/Fixture.tsx", line: 5, column: 3, callback: "read" },
        { file: "utils/Fixture.tsx", line: 6, column: 3, callback: "read" },
        { file: "utils/Fixture.tsx", line: 7, column: 3, callback: "read" },
      ],
    },
    {
      name: "immediately invoked function",
      text: `import { useStableCallback } from "./useStableCallback";\nfunction Probe() {\n  const read = useStableCallback(() => 1);\n  (() => read())();\n  return null;\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 4, column: 10, callback: "read" },
      ],
    },
    {
      name: "React useMemo alias and lazy initializers",
      text: `import { useStableCallback } from "./useStableCallback";\nimport { useMemo as memo, useState as state, useReducer as reducer } from "react";\nfunction Probe() {\n  const read = useStableCallback(() => 1);\n  memo(() => read(), []);\n  state(() => read());\n  reducer((x) => x, 0, () => read());\n  return null;\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 5, column: 14, callback: "read" },
        { file: "utils/Fixture.tsx", line: 6, column: 15, callback: "read" },
        { file: "utils/Fixture.tsx", line: 7, column: 30, callback: "read" },
      ],
    },
    {
      name: "passing a stable callback to an eager initializer",
      text: `import { useStableCallback } from "./useStableCallback";\nimport * as React from "react";\nfunction Probe() {\n  const read = useStableCallback(() => 1);\n  React.useMemo(read, []);\n  return null;\n}`,
      expected: [
        { file: "utils/Fixture.tsx", line: 5, column: 17, callback: "read" },
      ],
    },
  ])("reports exact diagnostic values for $name", ({ text, expected }) => {
    expect(
      findStableCallbackRenderCalls({ rel: "utils/Fixture.tsx", text }),
    ).toEqual(expected);
  });

  it("accepts deferred callbacks and lexical shadows", () => {
    const source: SourceInput = {
      rel: "utils/Fixture.tsx",
      text: `import { useStableCallback } from "./useStableCallback";\nimport { useEffect } from "react";\nfunction Probe({ Child, observer }) {\n  const read = useStableCallback(() => 1);\n  useEffect(() => read(), [read]);\n  observer.observe(read);\n  const child = <Child onClick={() => read()} value={read} />;\n  { const read = () => 2; read(); }\n  try { throw () => 2; } catch (read) { read(); }\n  for (let read = () => 2; false; ) { read(); }\n  switch (0) { case 0: let read = () => 2; read(); }\n  ((read) => read())(() => 3);\n  return child;\n}`,
    };
    expect(findStableCallbackRenderCalls(source)).toEqual([]);
  });

  it("fails when a source file cannot be parsed", () => {
    expect(() =>
      findStableCallbackRenderCalls({
        rel: "utils/Invalid.tsx",
        text: "function Probe( {",
      }),
    ).toThrow();
  });

  it("rejects every current stable callback declaration after an in-memory mutation", () => {
    const mutations = pristineProduction()
      .stable.map(stableDeclarationMutation)
      .filter((mutation): mutation is FileMutation => mutation !== null);
    expect(
      mutations
        .flatMap(({ source, callbacks }) =>
          callbacks.map((callback) => `${source.rel}:${callback}`),
        )
        .sort(),
    ).toEqual([
      "home/HelpDialog.tsx:acceptsSession",
      "hooks/useAudioTransport.ts:playbackInputs",
      "hooks/useCommitRange.ts:restoreSaved",
      "hooks/useFileMetaPoll.ts:fetchCurrentMeta",
      "hooks/useFileMetaPoll.ts:notifyChange",
      "hooks/useGuestSync.ts:applySession",
      "hooks/useHostSync.ts:applyRemote",
      "hooks/useHostSync.ts:applySession",
      "hooks/useHostSync.ts:shouldHandleSession",
      "hooks/useLongPress.ts:fireLongPress",
      "hooks/usePipelineJob.ts:acceptsAttachment",
      "hooks/usePipelineJob.ts:apply",
      "hooks/usePipelineJob.ts:attachEvents",
      "hooks/usePipelineJob.ts:publishFrame",
      "hooks/usePollWhileVisible.ts:errorStable",
      "hooks/usePollWhileVisible.ts:fetchStable",
      "hooks/usePollWhileVisible.ts:resultStable",
      "hooks/useTimelineFocusRegion.ts:set",
      "panels/HostPickButton.tsx:picked",
      "panels/VideoCollectMedia.tsx:reloadCameras",
      "panels/VideoCollectMedia.tsx:tellWorking",
      "presence/PresenceGhostLayer.tsx:updateGhosts",
      "presence/usePresencePublisher.ts:publish",
      "record/storageQuota.ts:refresh",
      "record/upload/useKeeperRecoveryActions.ts:canRecover",
      "record/upload/useKeeperRecoveryActions.ts:onRecovered",
      "record/upload/useKeeperRecoveryActions.ts:onRunEnd",
      "record/upload/useKeeperRecoveryActions.ts:recoveredNotice",
      "record/useRecordLiveComments.ts:sendComment",
      "record/useRecordSync.ts:currentName",
      "review/ReviewQueue.tsx:keep",
      "review/ReviewQueue.tsx:pick",
      "review/ReviewQueue.tsx:verb",
      "stage/dialogs/HostMcpDialog.tsx:acceptsSession",
      "stage/dialogs/HostMcpDialog.tsx:announce",
      "stage/edit/script/ScriptHost.tsx:handFocusBack",
      "stage/edit/script/ScriptHost.tsx:onSelect",
      "stage/edit/script/ScriptHost.tsx:onUpdate",
      "stage/edit/script/useScriptFind.ts:advance",
      "stage/edit/script/useScriptFind.ts:closeBar",
      "stage/edit/script/useScriptFind.ts:openBar",
      "stage/edit/script/useScriptFixText.tsx:commit",
      "stage/edit/script/useScriptFixText.tsx:onFixText",
      "stage/edit/script/useScriptPlayback.ts:onFollowChange",
      "stage/edit/script/useScriptPlayback.ts:onSeek",
      "stage/edit/script/useScriptPlayback.ts:onSeekTurn",
      "stage/edit/script/useScriptPlayback.ts:onUserScroll",
      "stage/edit/script/useScriptSelection.ts:onCaret",
      "stage/edit/script/useScriptSelection.ts:onClearSelection",
      "stage/edit/script/useScriptSelection.ts:onDeleteBefore",
      "stage/edit/script/useScriptSelection.ts:onSeamSelect",
      "stage/edit/script/useScriptSelection.ts:onSelect",
      "stage/edit/script/useScriptSelection.ts:onSuggestionSelect",
      "stage/edit/script/useScriptSpeaker.ts:onClose",
      "stage/edit/script/useScriptSpeaker.ts:onPick",
      "stage/edit/script/useScriptSpeaker.ts:onRename",
      "stage/edit/script/useScriptSpeaker.ts:onSpeaker",
      "stage/hosts/shareFlow.tsx:create",
      "stage/hosts/shareFlow.tsx:currentRows",
      "stage/hosts/shareFlow.tsx:holdCreate",
      "stage/hosts/shareFlow.tsx:refreshMix",
      "stage/hosts/useReviewComments.tsx:readFlipped",
      "stage/hosts/useReviewQueue.ts:land",
      "stage/hosts/useReviewQueue.ts:onDecide",
      "stage/hosts/useReviewQueue.ts:onFilter",
      "stage/hosts/useReviewQueue.ts:onHear",
      "stage/hosts/useReviewQueue.ts:onHold",
      "stage/hosts/useReviewQueue.ts:onOpenInEdit",
      "stage/hosts/useReviewQueue.ts:onSelectTake",
      "stage/hosts/useReviewQueue.ts:refreshStatus",
      "stage/hosts/useReviewQueue.ts:select",
      "stage/hosts/useReviewQueue.ts:selected",
      "stages/edit/CreateMenu.tsx:close",
      "stages/edit/FixTextField.tsx:arm",
      "stages/edit/FixTextField.tsx:disarm",
      "stages/edit/FixTextField.tsx:finish",
      "stages/edit/TargetChooser.tsx:close",
      "stages/prepare/useVocabulary.ts:currentProject",
      "stages/prepare/useVocabulary.ts:onTermsChange",
      "system/Clip.tsx:abort",
      "system/Clip.tsx:endNudge",
      "system/Clip.tsx:escapeDrag",
      "system/Envelope.tsx:cancel",
      "system/Envelope.tsx:click",
      "system/Envelope.tsx:endNudge",
      "system/Envelope.tsx:keyDown",
      "system/Envelope.tsx:keyUp",
      "system/Envelope.tsx:move",
      "system/Envelope.tsx:press",
      "system/Envelope.tsx:up",
      "system/InspectorSheet.tsx:finish",
      "system/InspectorSheet.tsx:fit",
      "system/InspectorSheet.tsx:measureName",
      "system/MarkerLane.tsx:blur",
      "system/MarkerLane.tsx:bodyKey",
      "system/MarkerLane.tsx:cancel",
      "system/MarkerLane.tsx:click",
      "system/MarkerLane.tsx:edgeKey",
      "system/MarkerLane.tsx:endNudge",
      "system/MarkerLane.tsx:finishNudge",
      "system/MarkerLane.tsx:keyUp",
      "system/MarkerLane.tsx:measureButton",
      "system/MarkerLane.tsx:move",
      "system/MarkerLane.tsx:press",
      "system/MarkerLane.tsx:select",
      "system/MarkerLane.tsx:up",
      "system/RoomView.tsx:dismissStageSheet",
      "system/Ruler.tsx:endNudge",
      "system/TrackHeader.tsx:commitLevel",
      "system/clippedText.ts:measure",
      "system/markerLaneLeaves.tsx:measure",
      "system/useFocusRescue.ts:resolve",
      "system/useGrab.ts:abort",
      "system/useGrab.ts:canGrab",
      "system/useGrab.ts:onEnd",
      "system/useGrab.ts:onMove",
      "system/useGrab.ts:onStart",
      "system/useGrab.ts:slopOf",
      "system/useGrab.ts:stopWatching",
      "timeline/ClipBlock.tsx:cancelBodyDrag",
      "timeline/MarkerLaneHost.tsx:begin",
      "timeline/MarkerLaneHost.tsx:commit",
      "timeline/MarkerLaneHost.tsx:finish",
      "timeline/MarkerLaneHost.tsx:onSelect",
      "timeline/MarkerLaneHost.tsx:stillThere",
      "timeline/OverlayLane.tsx:onLaneStep",
      "timeline/OverlayLane.tsx:onSelect",
      "timeline/TimelineCreateMenu.tsx:restoreFocus",
      "timeline/TimelinePresence.tsx:goTo",
      "timeline/TimelineView.tsx:fitFromRuler",
      "timeline/TimelineView.tsx:measure",
      "timeline/TimelineView.tsx:onClipBodyEnd",
      "timeline/TimelineView.tsx:onClipBodyStart",
      "timeline/TimelineView.tsx:onClipMoveCancel",
      "timeline/TimelineView.tsx:onClipMoveCommit",
      "timeline/TimelineView.tsx:onClipMovePreview",
      "timeline/TimelineView.tsx:onSeek",
      "timeline/TimelineView.tsx:onSelectAppliedMute",
      "timeline/TimelineView.tsx:onSelectClip",
      "timeline/TimelineView.tsx:onSelectPending",
      "timeline/TimelineView.tsx:onSelectSeam",
      "timeline/TimelineView.tsx:seekFromRuler",
      "timeline/usePresenceGroup.tsx:choose",
      "timeline/usePresenceGroup.tsx:close",
      "timeline/usePresenceGroup.tsx:onGroup",
      "timeline/useSplitAtPointer.ts:showCurrent",
      "timeline/useTimelineHitRouting.tsx:onAmbiguousTap",
      "timeline/useTouchPress.ts:longPress",
      "timeline/useTouchPress.ts:unmount",
      "ui/BottomSheet.tsx:measureSlot",
      "ui/Dialog.tsx:dismissNow",
      "ui/InlineConfirm.tsx:keep",
      "ui/useAnchoredPanel.ts:place",
      "ui/useDialogModal.ts:close",
      "video/useRunningVideoJob.ts:ended",
    ]);
    for (const { source, expected } of mutations) {
      expect(findStableCallbackRenderCalls(source), source.rel).toEqual(
        expected,
      );
    }
  });

  it("finds no render-time call of a stable callback in production sources that use useStableCallback", () => {
    for (const source of pristineProduction().stable) {
      expect(findStableCallbackRenderCalls(source), source.rel).toEqual([]);
    }
  });
});

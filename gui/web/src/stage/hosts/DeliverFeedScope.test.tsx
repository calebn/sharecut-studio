import { act, render, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { DeliverStageProps } from "../../stages/deliver/DeliverStage";
import { READY } from "../../stages/deliver/feedFixture";
import { KEY } from "../../stages/deliver/feedLogic";
import type { FeedView } from "../../types/feedView";
import { DeliverFeedScope } from "./DeliverFeedScope";

const seen = vi.hoisted(() => [] as string[]);
const mounts = vi.hoisted(() => ({ count: 0 }));

vi.mock("../../stages/deliver/DeliverStage", async () => {
  const { useEffect } = await import("react");
  return {
    DeliverStage: ({ feed }: DeliverStageProps) => {
      useEffect(() => {
        mounts.count += 1;
      }, []);
      const title = feed?.data.served?.view.item[KEY.title]?.value;
      const line = `${feed?.data.load}:${typeof title === "string" ? title : ""}`;
      seen.push(line);
      return <p>{line}</p>;
    },
  };
});

const titled = (value: string): FeedView => ({
  ...READY,
  item: {
    ...READY.item,
    [KEY.title]: {
      value,
      source: { kind: "pinned", by: "person", drifted: false },
    },
  },
});

const reply = (view: FeedView) =>
  new Response(JSON.stringify({ view, itemXml: "<item/>" }), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

const fetchMock = vi.fn<(url: string) => Promise<Response>>();

beforeEach(() => {
  seen.length = 0;
  mounts.count = 0;
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function scope(path: string, bodyKey = path) {
  return (
    <DeliverFeedScope
      key={path}
      projectPath={path}
      bodyKey={bodyKey}
      feed={{ onOpenSource: () => {} }}
      facts={{} as DeliverStageProps["facts"]}
      total={60}
      initialSettings={{
        formats: ["mp3"],
        loudness: "podcast",
        part: { mode: "whole" },
      }}
      initialChapters={[]}
      initialClips={[]}
      exportState={{ phase: "never" }}
      getPlayheadSec={() => 0}
      onFix={() => {}}
      onExport={() => {}}
      onPlayFrom={() => {}}
      onPlayClip={() => {}}
      onFindClips={() => {}}
      onOpenClipInEdit={() => {}}
    />
  );
}

describe("DeliverFeedScope", () => {
  it("never shows the old project's listing after a project switch", async () => {
    fetchMock.mockResolvedValueOnce(reply(titled("Alpha episode")));
    const view = render(scope("/a.sharecut"));
    await view.findByText("ready:Alpha episode");

    let answerB: (r: Response) => void = () => {};
    fetchMock.mockReturnValueOnce(
      new Promise<Response>((resolve) => {
        answerB = resolve;
      }),
    );
    seen.length = 0;
    view.rerender(scope("/b.sharecut"));
    expect(seen).not.toContain("ready:Alpha episode");
    expect(view.getByText("loading:")).toBeTruthy();
    await act(async () => answerB(reply(titled("Beta episode"))));
    await view.findByText("ready:Beta episode");
    expect(seen.some((line) => line.includes("Alpha"))).toBe(false);
  });

  it("keeps the listing when the body remounts on a new draft page", async () => {
    fetchMock.mockResolvedValue(reply(titled("Alpha episode")));
    const view = render(scope("/a.sharecut", "/a.sharecut|1"));
    await view.findByText("ready:Alpha episode");
    seen.length = 0;
    view.rerender(scope("/a.sharecut", "/a.sharecut|2"));
    await waitFor(() => expect(mounts.count).toBe(2));
    expect(seen[0]).toBe("ready:Alpha episode");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

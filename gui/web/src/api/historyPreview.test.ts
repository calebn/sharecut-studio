import { afterEach, describe, expect, it, vi } from "vitest";
import { minimalProject } from "../test/fixtures";
import { wireTranscript } from "../test/wireWords";
import { loadHistoryPreview } from "./history";

const word = {
  text: "Um.",
  start: 0,
  end: 1,
  word_index: 0,
  timeline_start: 2,
  timeline_end: 3,
  mappable: true,
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("loadHistoryPreview", () => {
  it("puts the previewed words on their rows", async () => {
    const view = {
      ...minimalProject(),
      transcript: wireTranscript({
        utterances: [
          {
            track_id: "host",
            speaker: "Host",
            start: 0,
            end: 1,
            text: "Um.",
            words: [word],
          },
        ],
      }),
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ view }))),
    );

    const preview = await loadHistoryPreview("/tmp/p.json", {
      entryId: "e1" as never,
    });
    const shown = preview.view as unknown as ReturnType<typeof minimalProject>;

    expect(shown.transcript?.utterances[0]?.words).toMatchObject([word]);
    expect(shown.transcript).not.toHaveProperty("words");
  });
});

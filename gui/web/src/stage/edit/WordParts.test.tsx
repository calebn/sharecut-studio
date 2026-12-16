import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import type { TranscriptWordView } from "../../types/project";
import { wordSelection } from "../../utils/rangeSelect";
import { useWordSections } from "./wordSections";

const TIP = "Possible transcription with no matching speech";

function projectWith(extra: Partial<TranscriptWordView>) {
  return minimalProject({
    tracks: [sampleTrack({ id: "host", duration_sec: 10 })],
    clips: {
      tracks: {
        host: [
          {
            id: "c-host",
            track_id: "host",
            source_id: null,
            source_duration_sec: 10,
            recording_key: null,
            source_start: 0,
            source_end: 10,
            timeline_start: 0,
            timeline_end: 10,
            fade_in_ms: 0,
            fade_out_ms: 0,
            join_in_mode: "fade",
            mute_regions: [],
          },
        ],
      },
      clip_count: 1,
    },
    transcript: {
      utterances: [
        {
          track_id: "host",
          speaker: "Host",
          start: 0,
          end: 1,
          text: "hello",
          mappable: true,
          timeline_start: 0,
          timeline_end: 1,
          words: [
            {
              text: "hello",
              start: 0,
              end: 1,
              timeline_start: 0,
              timeline_end: 1,
              word_index: 0,
              confidence: 0.9,
              ...extra,
            },
          ],
        },
      ],
    },
  });
}

function Sheet() {
  const sections = useWordSections(
    wordSelection({ trackId: "host", sourceId: null, wordIndex: 0 }),
  );
  return (
    <div>
      {sections?.flatMap((section) =>
        section.rows.map((row) => (
          <div key={`${section.id}:${row.id}`}>{row.control}</div>
        )),
      )}
    </div>
  );
}

describe("word sheet hallucination line", () => {
  beforeEach(() => {
    useDawStore.setState({ projectPath: "/tmp/ep", selection: null });
  });

  it("shows the visible explanation for a flagged word", async () => {
    useDawStore.setState({
      project: projectWith({ suspect_hallucination: true }),
    });
    const { container } = render(<Sheet />);
    expect(screen.getByText(TIP)).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it.each([
    ["an unflagged word", {}],
    [
      "a suppressed flagged word",
      { suspect_hallucination: true, suppressed: true },
    ],
    ["an ignored flagged word", { suspect_hallucination: true, ignored: true }],
  ] as const)("shows nothing for %s", (_name, extra) => {
    useDawStore.setState({ project: projectWith(extra) });
    render(<Sheet />);
    expect(screen.queryByText(TIP)).not.toBeInTheDocument();
  });

  it("omits the range section for a resolved single word unless range state needs it", () => {
    let ids: string[] = [];
    function Probe() {
      const sections = useWordSections(
        wordSelection({ trackId: "host", sourceId: null, wordIndex: 0 }),
      );
      ids = sections?.map((s) => s.id) ?? [];
      return null;
    }
    useDawStore.setState({ project: projectWith({}), rangeBusy: false });
    render(<Probe />);
    expect(ids).toEqual(["word", "actions"]);

    useDawStore.setState({ rangeBusy: true });
    render(<Probe />);
    expect(ids).toEqual(["range", "word", "actions"]);
    useDawStore.setState({ rangeBusy: false });
  });
});

describe("word run sheet", () => {
  const target = (i: number) => ({
    track_id: "host",
    source_id: null,
    word_index: i,
  });
  function twoWords(second: Partial<TranscriptWordView>) {
    const project = projectWith({ timing_target: target(0) });
    const words = project.transcript!.utterances[0]!.words!;
    words.push({
      text: "there",
      start: 1,
      end: 2,
      timeline_start: 1,
      timeline_end: 2,
      word_index: 1,
      timing_target: target(1),
      ...second,
    });
    return project;
  }
  function ids() {
    let found: string[] = [];
    function Probe() {
      const sections = useWordSections({
        kind: "transcriptRange",
        trackId: "host",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 1,
      });
      found = sections?.map((s) => s.id) ?? [];
      return null;
    }
    render(<Probe />);
    return found;
  }
  beforeEach(() => {
    useDawStore.setState({ projectPath: "/tmp/ep", selection: null });
  });

  it("adds the run's timing after its range", () => {
    useDawStore.setState({ project: twoWords({}) });
    expect(ids()).toEqual(["range", "timing"]);
  });

  it("leaves timing out when the stored words are not consecutive", () => {
    useDawStore.setState({ project: twoWords({ timing_target: target(4) }) });
    expect(ids()).toEqual(["range"]);
  });
});

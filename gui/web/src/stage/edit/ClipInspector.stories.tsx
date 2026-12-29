import type { Meta, StoryObj } from "@storybook/react-vite";
import { useState } from "react";
import { fn } from "storybook/test";
import { viewportStoryParameters } from "../../storybook/storyLayout";
import {
  type InspectorSection,
  InspectorSheet,
} from "../../system/InspectorSheet";
import { AnchorMark, Framed } from "../../system/inspectorSheetFixtures";
import {
  EPISODE_DURATION_SEC,
  episode,
  MIRA,
  selections,
} from "../../test/episodeFixture";
import { clipRow, editBoundaries } from "../../test/fixtures";
import { episodeBeforeEach, withEpisode } from "../../test/withEpisode";
import type { Selection } from "../../types/project";
import { useClipSections } from "./clipSections";

function ClipCard({
  phone = false,
  selection = selections.clip,
}: {
  phone?: boolean;
  selection?: Selection;
}) {
  const sections: readonly InspectorSection[] =
    useClipSections(selection) ?? [];
  const [detent, setDetent] = useState<"half" | "full" | "dock">("half");
  return (
    <Framed>
      {(bounds) => {
        const anchor = { x: bounds.width * 0.4, y: 72, width: 160, height: 40 };
        return phone ? (
          <InspectorSheet
            form="phone"
            icon="sliders-horizontal"
            name="Mira clip"
            sections={sections}
            detent={detent}
            onDetentChange={setDetent}
            onDismiss={fn()}
            onClose={fn()}
          />
        ) : (
          <>
            <AnchorMark anchor={anchor} />
            <InspectorSheet
              form="card"
              icon="sliders-horizontal"
              name="Mira clip"
              sections={sections}
              anchor={anchor}
              bounds={bounds}
              onClose={fn()}
            />
          </>
        );
      }}
    </Framed>
  );
}

const meta: Meta = {
  title: "Stages/Edit/ClipInspector",
  beforeEach: episodeBeforeEach,
  decorators: [withEpisode],
  render: () => <ClipCard />,
  parameters: {
    ...viewportStoryParameters,
    episode: { project: episode(), role: "editor", selection: selections.clip },
    docs: {
      ...viewportStoryParameters.docs,
      description: {
        component:
          "The live clip body (`useClipSections`) in an Inspector card, read from the hydrated episode: source edges and fades are Scrub fields; a Viewer link sees the same values read-only.",
      },
    },
  },
};

export default meta;
type Story = StoryObj;

export const Clip: Story = {};

export const ClipPhone: Story = {
  render: () => <ClipCard phone />,
  globals: { viewport: { value: "mobile360", isRotated: false } },
};

export const ClipReadOnly: Story = {
  parameters: {
    episode: { project: episode(), role: "viewer", selection: selections.clip },
  },
};

const THIRD_SEC = EPISODE_DURATION_SEC / 3;
const joinedClips = [
  clipRow({
    id: "clip-mira-a",
    track_id: MIRA,
    source_end: THIRD_SEC,
    timeline_end: THIRD_SEC,
    source_duration_sec: EPISODE_DURATION_SEC,
    fade_out_ms: 80,
    recording_key: "mira-voice-take-1",
  }),
  clipRow({
    id: "clip-mira-b",
    track_id: MIRA,
    source_start: THIRD_SEC,
    source_end: 2 * THIRD_SEC,
    timeline_start: THIRD_SEC,
    timeline_end: 2 * THIRD_SEC,
    source_duration_sec: EPISODE_DURATION_SEC,
    fade_in_ms: 120,
    fade_out_ms: 60,
    join_left_clip_id: "clip-mira-a",
    recording_key: "mira-voice-take-1",
  }),
  clipRow({
    id: "clip-mira-c",
    track_id: MIRA,
    source_start: 2 * THIRD_SEC,
    source_end: EPISODE_DURATION_SEC,
    timeline_start: 2 * THIRD_SEC,
    timeline_end: EPISODE_DURATION_SEC,
    source_duration_sec: EPISODE_DURATION_SEC,
    fade_in_ms: 60,
    join_left_clip_id: "clip-mira-b",
    recording_key: "mira-voice-take-1",
  }),
];
const joined = episode();
joined.clips = {
  tracks: { ...joined.clips.tracks, [MIRA]: joinedClips },
  clip_count: joinedClips.length + 1,
};
joined.edit_boundaries = editBoundaries(joinedClips);
const joinedSelection: Selection = {
  kind: "clip",
  id: "clip-mira-b",
  trackId: MIRA,
};

export const ClipJoins: Story = {
  render: () => <ClipCard selection={joinedSelection} />,
  parameters: {
    episode: { project: joined, role: "editor", selection: joinedSelection },
  },
};

export const ClipJoinsPhone: Story = {
  render: () => <ClipCard phone selection={joinedSelection} />,
  globals: { viewport: { value: "mobile360", isRotated: false } },
  parameters: {
    episode: { project: joined, role: "editor", selection: joinedSelection },
  },
};

export const ClipJoinsReadOnly: Story = {
  render: () => <ClipCard selection={joinedSelection} />,
  parameters: {
    episode: { project: joined, role: "viewer", selection: joinedSelection },
  },
};

const multiSelection: Selection = {
  kind: "clip",
  id: "clip-mira-a",
  trackId: MIRA,
  ids: ["clip-mira-a", "clip-mira-b"],
};

export const MultiClip: Story = {
  render: () => <ClipCard selection={multiSelection} />,
  parameters: {
    episode: { project: joined, role: "editor", selection: multiSelection },
  },
};

const gainedClips = joinedClips.map((c) =>
  c.id === "clip-mira-a" ? { ...c, gain_db: -6 } : c,
);
const gained = episode();
gained.clips = {
  tracks: { ...gained.clips.tracks, [MIRA]: gainedClips },
  clip_count: gainedClips.length + 1,
};
gained.edit_boundaries = editBoundaries(gainedClips);
const gainedSelection: Selection = {
  kind: "clip",
  id: "clip-mira-a",
  trackId: MIRA,
};

export const Gain: Story = {
  render: () => <ClipCard selection={gainedSelection} />,
  parameters: {
    episode: { project: gained, role: "editor", selection: gainedSelection },
  },
};

export const GainReadOnly: Story = {
  render: () => <ClipCard selection={gainedSelection} />,
  parameters: {
    episode: { project: gained, role: "viewer", selection: gainedSelection },
  },
};

export const GainMixed: Story = {
  render: () => <ClipCard selection={multiSelection} />,
  parameters: {
    episode: { project: gained, role: "editor", selection: multiSelection },
  },
};

function withClips(clips: typeof joinedClips) {
  const project = episode();
  project.clips = {
    tracks: { ...project.clips.tracks, [MIRA]: clips },
    clip_count: clips.length + 1,
  };
  project.edit_boundaries = editBoundaries(clips);
  return project;
}
const curvedClips = joinedClips.map((c) =>
  c.id === "clip-mira-a"
    ? {
        ...c,
        fade_in_ms: 80,
        fade_in_curve: "s" as const,
        fade_out_curve: "equal_power" as const,
      }
    : c,
);
const curved = withClips(curvedClips);
const curvedSelection: Selection = {
  kind: "clip",
  id: "clip-mira-a",
  trackId: MIRA,
};

export const FadeCurve: Story = {
  render: () => <ClipCard selection={curvedSelection} />,
  parameters: {
    episode: { project: curved, role: "editor", selection: curvedSelection },
  },
};

export const FadeCurvePhone: Story = {
  render: () => <ClipCard phone selection={curvedSelection} />,
  globals: { viewport: { value: "mobile360", isRotated: false } },
  parameters: {
    episode: { project: curved, role: "editor", selection: curvedSelection },
  },
};

export const FadeCurveMixed: Story = {
  render: () => <ClipCard selection={multiSelection} />,
  parameters: {
    episode: { project: curved, role: "editor", selection: multiSelection },
  },
};

const cutClips = curvedClips.map((c) =>
  c.id === "clip-mira-b" ? { ...c, join_in_mode: "cut" } : c,
);
const cutJoin = withClips(cutClips);

export const FadeCurveAtCut: Story = {
  render: () => <ClipCard selection={joinedSelection} />,
  parameters: {
    episode: { project: cutJoin, role: "editor", selection: joinedSelection },
  },
};

const blendedClips = curvedClips.map((c) =>
  c.id === "clip-mira-b"
    ? {
        ...c,
        join_in_mode: "crossfade",
        join_crossfade_ms: 100,
        join_borrow_sec: 0.05,
      }
    : c,
);
const blended = withClips(blendedClips);

export const FadeCurveBlended: Story = {
  render: () => <ClipCard selection={joinedSelection} />,
  parameters: {
    episode: { project: blended, role: "editor", selection: joinedSelection },
  },
};

const shortClipSelection: Selection = {
  kind: "clip",
  id: "clip-mira-short",
  trackId: MIRA,
};
const atClipBound = withClips([
  clipRow({
    id: "clip-mira-short",
    track_id: MIRA,
    source_end: 0.4,
    timeline_end: 0.4,
    source_duration_sec: EPISODE_DURATION_SEC,
    fade_in_ms: 400,
    recording_key: "mira-voice-take-1",
  }),
]);

/** A 400 ms dialogue fade fills a 400 ms clip: no join fade limit applies, and the note says the clip is the bound. */
export const FadeAtClipBound: Story = {
  render: () => <ClipCard selection={shortClipSelection} />,
  parameters: {
    episode: {
      project: atClipBound,
      role: "editor",
      selection: shortClipSelection,
    },
  },
};

const unmeasuredSelection: Selection = {
  kind: "clip",
  id: "clip-mira-unmeasured",
  trackId: MIRA,
};
const unmeasured = withClips([
  clipRow({
    id: "clip-mira-unmeasured",
    track_id: MIRA,
    source_start: 1,
    source_end: 5,
    timeline_start: 0,
    timeline_end: 4,
    source_duration_sec: null,
  }),
]);

/** Clips whose source duration is unknown omit the source mini-map cleanly instead of inventing a length. */
export const SourceUnmeasured: Story = {
  render: () => <ClipCard selection={unmeasuredSelection} />,
  parameters: {
    episode: {
      project: unmeasured,
      role: "editor",
      selection: unmeasuredSelection,
    },
  },
};

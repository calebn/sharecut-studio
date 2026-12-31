import { afterEach, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { trackIsAudible } from "../utils/audio";
import { useDawStore } from "./dawStore";

const PATH = "/tmp/test/episode.sharecut";
const store = () => useDawStore.getState();
const show = (...ids: string[]) =>
  minimalProject({ tracks: ids.map((id) => sampleTrack({ id })) });

afterEach(() =>
  useDawStore.setState({
    project: null,
    historyPreviewLive: null,
    soloTracks: {},
    agentAudition: null,
  }),
);

it.each([
  { gone: "guest", back: { cohost: true } },
  { gone: "cohost", back: {} },
])(
  "after an assistant played one track and $gone went, the person hears the rest as before",
  ({ gone, back }) => {
    const ids = ["host", "guest", "cohost"];
    store().hydrate(PATH, show(...ids));
    const hearing = {
      auditionMode: store().auditionMode,
      editedAudition: store().editedAudition,
      viewerMute: store().viewerMute,
    };
    const soloTracks = { guest: true };
    useDawStore.setState({
      isPlaying: true,
      soloTracks,
      agentAudition: {
        before: { ...hearing, soloTracks: { cohost: true } },
        during: { ...hearing, soloTracks },
        untilSec: 8,
      },
    });
    store().setProject(show(...ids.filter((id) => id !== gone)));
    store().setIsPlaying(false);
    expect(store().soloTracks).toEqual(back);
  },
);

it.each([
  { by: "an edit", viewing: "now" },
  { by: "an edit", viewing: "an older version" },
  { by: "a refresh", viewing: "now" },
  { by: "a refresh", viewing: "an older version" },
])(
  "$by without the soloed track ends its solo while viewing $viewing",
  ({ by, viewing }) => {
    store().hydrate(PATH, show("host", "guest", "cohost"));
    const load = (next: ReturnType<typeof show>) =>
      by === "an edit" ? store().setProject(next) : store().hydrate(PATH, next);
    store().setSoloMap({ guest: true });
    load(show("cohost", "guest", "host"));
    if (viewing === "an older version") {
      useDawStore.setState({
        historyPreviewLive: store().project,
        project: show("host"),
      });
    }
    expect(store().soloTracks).toEqual({ guest: true });
    load(show("cohost", "host"));
    expect(store().soloTracks).toEqual({});
    expect(trackIsAudible("host", false, {}, store().soloTracks)).toBe(true);
  },
);

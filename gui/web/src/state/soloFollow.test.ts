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
  }),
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

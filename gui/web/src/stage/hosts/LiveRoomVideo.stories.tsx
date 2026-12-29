import type { Meta, StoryObj } from "@storybook/react-vite";
import { userEvent, within } from "storybook/test";
import type { RecordSessionSummary } from "../../record";
import { useRecordHostStore } from "../../record";
import {
  studioViewports,
  viewportStoryParameters,
} from "../../storybook/storyLayout";
import { LiveRoomVideo } from "./LiveRoomVideo";
import { LiveRoomVideoHost } from "./liveVideoHost";
import {
  LIVE_VIDEO_SESSION_ID,
  liveVideoFeed,
  NOTHING,
  person,
  video,
} from "./liveVideoStoryData";

const meta: Meta<typeof LiveRoomVideo> = {
  title: "Stages/Record/Camera video while the room is open",
  component: LiveRoomVideo,
  render: ({ sessionId, videoEnabled, sheet }) => (
    <LiveRoomVideoHost
      sessionId={sessionId}
      videoEnabled={videoEnabled}
      sheet={sheet}
    />
  ),
  args: { sessionId: LIVE_VIDEO_SESSION_ID, videoEnabled: true },
  parameters: {
    ...viewportStoryParameters,
    viewport: { options: studioViewports },
  },
};

export default meta;
type Story = StoryObj<typeof LiveRoomVideo>;

function strip(sessions: readonly RecordSessionSummary[]): Story {
  return {
    beforeEach: () => {
      useRecordHostStore
        .getState()
        .setRecoverySessions("/p", sessions, Date.now());
      return () =>
        useRecordHostStore.getState().setRecoverySessions(null, [], 0);
    },
    play: async ({ canvasElement }) => {
      await userEvent.click(
        within(canvasElement).getByRole("button", { name: /Camera video/ }),
      );
    },
  };
}

export const Checking = strip([]);

export const NotChecked = strip(
  liveVideoFeed([], { video_status: "unreadable" }),
);

export const NoneSent = strip(liveVideoFeed([person("Ava", NOTHING)]));

export const SomeSent = strip(
  liveVideoFeed([person("Ava", video({ saved_sec: 480, arriving_sec: 720 }))]),
);

export const StillToSend = strip(
  liveVideoFeed([
    person("Ava", video({ arriving_sec: 300, sending_sec: 300 })),
    person("Sam", video({ arriving_sec: 60, sending_sec: 60 })),
  ]),
);

export const NotAgreed = strip(
  liveVideoFeed([person("Ava", video({ not_agreed_sec: 60 }))]),
);

export const CheckOnePerson = strip(
  liveVideoFeed([
    person(
      "Ava",
      video({
        saved_sec: 480,
        refused: [
          { reason: "host_away", sec: 300, takes: [0], may_arrive: true },
        ],
      }),
    ),
  ]),
);

export const CheckSeveralPeople = strip(
  liveVideoFeed([
    person("Ava", video({ failed_sec: 60 })),
    person(
      "Sam",
      video({
        refused: [
          { reason: "too_large", sec: 300, takes: [0], may_arrive: false },
        ],
      }),
    ),
  ]),
);

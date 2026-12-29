import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";
import { useRecordHostStore } from "../../record/hostStore";
import type { RecordSessionSummary } from "../../record/types";
import { expectNoA11yViolations } from "../../test/a11y";
import type { SessionVideo } from "../../types/api.generated";
import { LiveRoomVideoHost } from "./liveVideoHost";

const video = (over: Partial<SessionVideo> = {}): SessionVideo => ({
  saved_sec: 0,
  arriving_sec: 0,
  sending_sec: 0,
  held: [],
  not_agreed_sec: 0,
  unfinished_sec: 0,
  failed_sec: 0,
  unused: [],
  refused: [],
  ...over,
});

type Person = RecordSessionSummary["participants"][number];

const person = (name: string, v: SessionVideo | null): Person => ({
  participant_id: `p_${name.toLowerCase()}`,
  display_name: name,
  role: "guest",
  track_id: null,
  recovery_status: "received",
  missing_takes: [],
  landed_takes: [],
  land_failed_takes: [],
  conflict_reason: null,
  recovery_link: null,
  video: v,
});

const session = (
  over: Partial<RecordSessionSummary> = {},
): RecordSessionSummary => ({
  session_id: "s2",
  number: 2,
  planned_number: 2,
  name: null,
  state: "open",
  target_kind: "end",
  video_status: "ok",
  takes: [{ take_index: 0, recording_ms: 600_000 }],
  participants: [],
  landed: false,
  ended_at: null,
  ...over,
});

const publish = (...sessions: RecordSessionSummary[]) =>
  act(() =>
    useRecordHostStore
      .getState()
      .setRecoverySessions("/p", sessions, Date.now()),
  );

const mount = (videoEnabled = true, sheet = false) =>
  render(
    <LiveRoomVideoHost
      sessionId="s2"
      videoEnabled={videoEnabled}
      sheet={sheet}
    />,
  );

const toggle = () => screen.getByRole("button", { name: /Camera video/ });

const NOT_HERE = video({ sending_sec: 60, arriving_sec: 60 });
const TROUBLE = video({ failed_sec: 60 });
const SENT = video({ saved_sec: 60 });
const NOT_AGREED = video({ not_agreed_sec: 60 });
const PENDING = video({
  refused: [{ reason: "pending_full", sec: 60, takes: [0], may_arrive: true }],
});

describe("LiveRoomVideo", () => {
  beforeEach(() => {
    useRecordHostStore.getState().setRecoverySessions(null, [], 0);
  });

  it.each([
    ["video is off", [person("Ava", SENT)], false, {}],
    ["the host turned video off", [], true, { video_status: "off" as const }],
  ])("is absent when %s", (_why, participants, enabled, over) => {
    publish(session({ participants, ...over }));
    const { container } = mount(enabled);
    expect(container).toBeEmptyDOMElement();
  });

  it("says it is checking until the session is in the feed", () => {
    publish(session({ session_id: "s1", participants: [person("Ava", SENT)] }));
    mount();
    expect(toggle()).toHaveTextContent("Checking…");
  });

  it.each([
    [[person("Ava", TROUBLE)], "Check Ava's video"],
    [
      [person("Ava", TROUBLE), person("Sam", video({ unfinished_sec: 5 }))],
      "Check video from 2 people",
    ],
    [
      [person("Ava", NOT_HERE), person("Sam", PENDING)],
      "Still to send: Ava, Sam",
    ],
    [
      ["Ava", "Sam", "Kim", "Lee"].map((name) => person(name, NOT_HERE)),
      "Still to send: 4 people",
    ],
    [[person("Ava", SENT), person("Sam", null)], "Some sent by Ava"],
    [
      ["Ava", "Sam", "Kim", "Lee"].map((name) => person(name, SENT)),
      "Some sent by 4 people",
    ],
    [[person("Ava", NOT_AGREED)], "Open for details"],
    [[person("Ava", null)], "No guest video yet"],
  ])("sums up as %#: %s", (participants, line) => {
    publish(session({ participants }));
    mount();
    expect(toggle()).toHaveTextContent(`Camera video${line}`);
  });

  it("leaves the host's own video to the camera panel", () => {
    const own = video({
      saved_sec: 60,
      arriving_sec: 60,
      failed_sec: 60,
    });
    const host = { ...person("Robin", own), participant_id: "p_host" };
    publish(session({ participants: [host, person("Ava", SENT)] }));
    mount();
    expect(toggle()).toHaveTextContent("Some sent by Ava");
    expect(screen.queryByText("Robin")).not.toBeInTheDocument();
  });

  it("says why the host's own video waits, to the host as you", async () => {
    const own = video({
      arriving_sec: 60,
      held: [{ reason: "disk_full", sec: 60 }],
    });
    const host = { ...person("Robin", own), participant_id: "p_host" };
    publish(session({ participants: [host] }));
    mount();
    expect(toggle()).toHaveTextContent("Check your video");
    await userEvent.click(toggle());
    expect(screen.getByText("Robin")).toBeInTheDocument();
    expect(screen.queryByText(/still to send|sent\./)).not.toBeInTheDocument();
    expect(screen.queryByText(/needs the room open/)).not.toBeInTheDocument();
  });

  it("says when the video couldn't be checked", () => {
    publish(session({ video_status: "unreadable" }));
    mount();
    expect(toggle()).toHaveTextContent("Couldn't be checked");
  });

  it("asks for attention for a disk or tool hold, not a pending limit or audio wait", () => {
    const held = (reason: "disk_full" | "waiting_audio") =>
      video({ arriving_sec: 60, held: [{ reason, sec: 60 }] });
    publish(session({ participants: [person("Ava", held("disk_full"))] }));
    mount();
    expect(toggle()).toHaveTextContent("Check Ava's video");
    publish(session({ participants: [person("Ava", held("waiting_audio"))] }));
    expect(toggle()).toHaveTextContent("Some sent by Ava");
    publish(session({ participants: [person("Ava", PENDING)] }));
    expect(toggle()).toHaveTextContent("Still to send: Ava");
  });

  it("asks the host to check a removed guest's video that no retry will bring", async () => {
    publish(
      session({
        removed_people: [
          {
            participant_id: "p_dara",
            display_name: "Dara",
            recorded_until: [],
            video: video({
              refused: [
                {
                  reason: "pending_full",
                  sec: 60,
                  takes: [0],
                  may_arrive: false,
                },
              ],
            }),
          },
        ],
      }),
    );
    mount();
    expect(toggle()).toHaveTextContent("Check Dara's video");
    await userEvent.click(toggle());
    expect(screen.getByRole("listitem")).toHaveTextContent(
      "they can save a copy and send it to you.",
    );
    expect(
      screen.queryByText("Video still to send needs the room open."),
    ).not.toBeInTheDocument();
  });

  it("starts closed, stays closed when trouble arrives, and opens to people in attention order", async () => {
    publish(session({ participants: [person("Ava", SENT)] }));
    const { container } = mount();
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    publish(
      session({
        participants: [person("Ava", SENT), person("Sam", TROUBLE)],
      }),
    );
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("list")).not.toBeInTheDocument();
    await expectNoA11yViolations(container);
    await userEvent.click(toggle());
    expect(toggle()).toHaveAttribute("aria-expanded", "true");
    const rows = screen.getAllByRole("listitem");
    expect(rows.map((row) => row.firstChild?.textContent)).toEqual([
      "Sam",
      "Ava",
    ]);
    expect(rows[1]).toHaveTextContent("Camera video: 1:00 saved.");
    expect(container).toHaveTextContent(
      "Guest video is sent in parts during a take, and joins the timeline after the take stops. Video a device hasn't started to send isn't counted.",
    );
    expect(container).not.toHaveTextContent("needs the room open");
    await expectNoA11yViolations(container);
  });

  it("says the room is needed for video still to come, with no bucket to set up", async () => {
    publish(
      session({
        participants: [
          person(
            "Ava",
            video({
              refused: [
                {
                  reason: "host_away",
                  sec: 60,
                  takes: [0],
                  may_arrive: true,
                },
              ],
            }),
          ),
        ],
      }),
    );
    mount();
    await userEvent.click(toggle());
    expect(
      screen.getByText("Video still to send needs the room open."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("opens as a sheet on a phone, with focus in its rows, and Close shuts it", async () => {
    publish(session({ participants: [person("Ava", TROUBLE)] }));
    mount(true, true);
    expect(toggle()).toHaveAttribute("aria-haspopup", "dialog");
    await userEvent.click(toggle());
    const sheet = screen.getByRole("dialog", { name: "Camera video" });
    expect(within(sheet).getByRole("listitem")).toHaveTextContent("Ava");
    await waitFor(() =>
      expect(document.activeElement).toHaveClass(
        "stage-host-record-video-body",
      ),
    );
    await expectNoA11yViolations(sheet);
    await userEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(toggle()).toHaveAttribute("aria-expanded", "false");
  });

  it("reads the room it is in, not an earlier one still open, and names a removed guest", async () => {
    publish(
      session({ session_id: "s1", participants: [person("Old", TROUBLE)] }),
      session({
        removed_people: [
          {
            participant_id: "p_sam",
            display_name: "Sam",
            recorded_until: [],
            video: NOT_HERE,
          },
        ],
      }),
    );
    mount();
    expect(toggle()).toHaveTextContent("Still to send: Sam");
    await userEvent.click(toggle());
    expect(
      within(screen.getByRole("listitem")).getByText("Sam (removed)"),
    ).toBeInTheDocument();
  });
});

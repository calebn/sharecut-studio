import type { SystemIconName } from "./icons";

export type PersonTileState =
  "waiting" | "joined" | "declined" | "lost" | "weak" | "saving" | "saved";

/** Glyph and plain text for each state; the text is always printed. */
export const PERSON_STATES: Record<
  PersonTileState,
  {
    icon: SystemIconName;
    text: string;
    tone: "neutral" | "warning" | "danger" | "success";
  }
> = {
  waiting: { icon: "circle", text: "Waiting", tone: "neutral" },
  joined: { icon: "door-open", text: "Joined", tone: "neutral" },
  declined: { icon: "x", text: "Didn't join", tone: "danger" },
  lost: { icon: "cloud-off", text: "Connection lost", tone: "warning" },
  weak: { icon: "triangle-alert", text: "Weak signal", tone: "warning" },
  saving: { icon: "progress-ring", text: "Saving", tone: "neutral" },
  saved: { icon: "circle-check", text: "Saved", tone: "success" },
};

/** Words on a live-room tile (RoomTile), shared with the vocabulary above. */
export const ROOM_TILE_TEXT = {
  joining: "Joining…",
  notInTake: "Not in this take yet",
  lost: "Reconnecting…",
  left: "Left",
  // The spec names the room tile state "Declined"; the flat PersonTile keeps its own wording.
  declined: "Declined",
  cantRecord: "Can't record on this device",
  weak: PERSON_STATES.weak.text,
  saved: PERSON_STATES.saved.text,
  needsFinish: "Finish saving",
  failed: "Couldn't save",
  notRecorded: "Not recorded",
  partlySaved: "Part missing",
  host: "host",
  you: "you",
  notWearingHeadphones: "not wearing headphones",
  // The host's view of a guest whose link is out of date (#6557).
  staleLink: "can't hear the room, their link is out of date",
  staleLinkTitle:
    "Can't hear the room: their link is out of date. Copy it from Invite and send it again.",
  // The host's view of a person whose page says it can't hear the room (#6557).
  cantHearLink: "can't hear the room, their link is incomplete",
  cantHearLinkTitle:
    "Can't hear the room: their link is incomplete. Copy it from Invite and send it again.",
  cantHearBrowser:
    "can't hear the room, their browser can't encrypt live audio",
  cantHearBrowserTitle:
    "Can't hear the room: their browser can't encrypt live audio. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
  cantHearEncrypt:
    "live audio or video stopped, their browser couldn't encrypt it",
  cantHearEncryptTitle:
    "Live audio or video stopped: their browser couldn't encrypt it. Ask them to update it or switch to a current Chrome, Edge, Firefox or Safari.",
  invite: "Invite",
  devices: "Devices",
} as const;

import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";
import {
  consentDetails,
  consentLine,
  DECLINED_TEXT,
  declinedPeek,
  joinFocus,
  joinGuestModel,
  joinHeadline,
  joinProducerModel,
  lateTakeLine,
  listenersLine,
  liveLockLine,
  mediaServerLine,
  micRow,
  STORAGE_BLOCKED_TEXT,
  storageSeenLine,
} from "./joinSheetModel";

const MAYA = { name: "Maya Okafor", colorIndex: 0 };
const JON = { name: "Jon", colorIndex: 3 };
const ANNEKE = { name: "Anneke de Vries", colorIndex: 1 };
const ROSA = { name: "Rosa Diaz", colorIndex: 4 };

const ready = {
  name: "Jon",
  mic: { status: "ready", input: "MacBook Mic", level: 0.3 },
  headphones: "on",
  headphonesRule: "required",
} as const;

describe("joinHeadline", () => {
  it.each([
    [[], "Join the room"],
    [[MAYA], "Maya is here"],
    [[MAYA, JON], "Maya and Jon are here"],
    [[MAYA, JON, ANNEKE], "Maya, Jon and Anneke are here"],
    [[MAYA, JON, ANNEKE, ROSA], "Maya, Jon and 2 others are here"],
  ])("%j reads %s", (people, text) => {
    expect(joinHeadline(people.map((person) => ({ person })))).toBe(text);
  });
});

describe("listenersLine", () => {
  it("names listeners and says they are not recorded", () => {
    expect(
      listenersLine([
        { person: MAYA, role: "host" },
        { person: ROSA, role: "producer" },
      ]),
    ).toBe("Rosa is listening and won't be recorded");
  });

  it("drops listeners with a blank name", () => {
    expect(
      listenersLine([
        { person: { name: " ", colorIndex: 1 }, role: "producer" },
        { person: ROSA, role: "producer" },
      ]),
    ).toBe("Rosa is listening and won't be recorded");
    expect(
      listenersLine([
        { person: { name: "", colorIndex: 1 }, role: "producer" },
      ]),
    ).toBeNull();
  });

  it("is absent with nobody listening", () => {
    expect(listenersLine([{ person: MAYA, role: "host" }])).toBeNull();
  });
});

describe("listenersLine with people looking in", () => {
  const here = [
    { person: MAYA, role: "host" as const },
    { person: ROSA, role: "producer" as const },
  ];

  it("is unchanged with nobody looking in", () => {
    expect(listenersLine(here, 0)).toBe(
      "Rosa is listening and won't be recorded",
    );
  });

  it("adds the one who is looking in and says they cannot hear", () => {
    expect(listenersLine(here, 1)).toBe(
      "Rosa is listening and won't be recorded. Someone with the producer link is looking in. They can see the room but can't hear it.",
    );
  });

  it("counts several, and stands alone with no listener", () => {
    expect(listenersLine([{ person: MAYA, role: "host" }], 2)).toBe(
      "2 people with the producer link are looking in. They can see the room but can't hear it.",
    );
  });
});

describe("consentLine", () => {
  it("names the host's project, or the host when unnamed", () => {
    expect(consentLine("Maya Okafor")).toBe(
      "You'll be recorded in full quality on this device. It saves to Maya's project when the take ends.",
    );
    expect(consentLine("Maya Okafor", false)).toBe(consentLine("Maya Okafor"));
    expect(consentLine(" ")).toBe(
      "You'll be recorded in full quality on this device. It saves to the host's project when the take ends.",
    );
  });

  it("adds camera and audio-only choice copy when videoCapable is true", () => {
    expect(consentLine("Maya Okafor", true)).toBe(
      "Your audio and camera (when on) are recorded in full quality on this device. It saves to Maya's project when the take ends, and you can stay audio-only or turn your camera off at any time.",
    );
    expect(consentLine(" ", true)).toContain("saves to the host's project");
  });
});

describe("consentDetails", () => {
  it("keeps the audio-only details unchanged when videoCapable is omitted or false", () => {
    expect(consentDetails("Maya Okafor")).toBe(
      "Recording starts when Maya starts a take and stops when the take ends. Your audio is saved on this device first, then sent to Maya's project. Joining means you agree to be recorded.",
    );
    expect(consentDetails("Maya Okafor", false)).toBe(
      consentDetails("Maya Okafor"),
    );
  });

  it("explains audio and camera local recording and staying audio-only when videoCapable is true", () => {
    expect(consentDetails("Maya Okafor", true)).toBe(
      "Recording starts when Maya starts a take and stops when the take ends. Your audio and camera video (when your camera is on) are saved on this device first, then sent to Maya's project. You can stay audio-only or turn your camera off at any time. Joining means you agree to be recorded.",
    );
  });
});

describe("a take that is already running", () => {
  it("says when the guest will be recorded from", () => {
    expect(lateTakeLine("Maya Okafor", "recording")).toBe(
      "Maya is already recording. You'll be recorded from the moment you join.",
    );
    expect(lateTakeLine("Maya Okafor", "paused")).toBe(
      "The take is paused. You'll be recorded when it resumes.",
    );
    expect(lateTakeLine(" ", "recording")).toBe(
      "The host is already recording. You'll be recorded from the moment you join.",
    );
  });

  it("changes when recording starts in the details, for audio and for video", () => {
    expect(consentDetails("Maya Okafor", false, "recording")).toBe(
      "Recording starts when you join and stops when the take ends. Your audio is saved on this device first, then sent to Maya's project. Joining means you agree to be recorded.",
    );
    expect(consentDetails("Maya Okafor", false, "paused")).toBe(
      "Recording starts when Maya resumes the take and stops when the take ends. Your audio is saved on this device first, then sent to Maya's project. Joining means you agree to be recorded.",
    );
    expect(consentDetails("Maya Okafor", true, "recording")).toBe(
      "Recording starts when you join and stops when the take ends. Your audio and camera video (when your camera is on) are saved on this device first, then sent to Maya's project. You can stay audio-only or turn your camera off at any time. Joining means you agree to be recorded.",
    );
    expect(consentDetails(" ", true, "paused")).toContain(
      "Recording starts when the host resumes the take",
    );
  });
});

describe("joinGuestModel", () => {
  it("is ready with all three rows done and no reason", () => {
    const model = joinGuestModel(ready);
    expect(model.rows.map((row) => row.state)).toEqual([
      "done",
      "done",
      "done",
    ]);
    expect(model.ready).toBe(true);
    expect(model.next).toBeNull();
    expect(model.primary).toEqual({
      label: "Join and record",
      reason: null,
      busy: false,
    });
  });

  it("leaves the name row open for a blank name", () => {
    expect(first(joinGuestModel({ ...ready, name: "  " }).rows).state).toBe(
      "queued",
    );
    expect(first(joinGuestModel({ ...ready, name: "123" }).rows).state).toBe(
      "done",
    );
  });

  it("names the name row first when the name and the mic are both unmet", () => {
    const model = joinGuestModel({
      name: "",
      mic: { status: "idle" },
      headphones: "off",
      headphonesRule: "required",
    });
    expect(model.next).toBe("name");
    expect(model.primary.reason).toBe("Add your name first");
  });

  it("names the first unmet row, in order", () => {
    expect(joinGuestModel({ ...ready, name: "" }).primary.reason).toBe(
      "Add your name first",
    );
    expect(
      joinGuestModel({ ...ready, mic: { status: "idle" }, headphones: "off" })
        .primary.reason,
    ).toBe("Allow your microphone first");
    expect(joinGuestModel({ ...ready, headphones: "off" }).primary.reason).toBe(
      "Put on headphones first",
    );
  });

  it.each([
    ["idle", "queued", "Allow your microphone first", "allow"],
    ["prompting", "running", "Answer your browser first", "allow"],
    ["denied", "needs-you", "Unblock your microphone first", "how-to"],
    ["lost", "failed", "Reconnect your microphone first", "retry"],
  ] as const)("the %s mic is a %s row", (status, state, reason, action) => {
    const model = joinGuestModel({ ...ready, mic: { status } });
    expect(at(model.rows, 1).state).toBe(state);
    expect(at(model.rows, 1).action?.kind).toBe(action);
    expect(model.primary.reason).toBe(reason);
    expect(model.ready).toBe(false);
  });

  it("words the denied and prompting rows", () => {
    expect(
      at(joinGuestModel({ ...ready, mic: { status: "denied" } }).rows, 1).title,
    ).toBe("Microphone blocked");
    expect(
      at(joinGuestModel({ ...ready, mic: { status: "prompting" } }).rows, 1)
        .detail,
    ).toBe("Waiting for your browser…");
  });

  it("shows the input name on a ready mic", () => {
    expect(at(joinGuestModel(ready).rows, 1).detail).toBe("MacBook Mic");
  });

  it("adds the too-loud line while the mic clips, and does not block joining", () => {
    const model = joinGuestModel({
      ...ready,
      mic: { status: "ready", input: "Mic", level: 1, clipped: true },
    });
    expect(model.micNotes.map((note) => note.text)).toEqual([
      "Too loud. Move back a little.",
    ]);
    expect(model.ready).toBe(true);
  });

  it("adds the low-space line, below the clip line", () => {
    const model = joinGuestModel({
      ...ready,
      lowStorage: true,
      mic: { status: "ready", input: "Mic", level: 1, clipped: true },
    });
    expect(model.micNotes.map((note) => note.text)).toEqual([
      "Too loud. Move back a little.",
      "Low space on this device. Close other tabs.",
    ]);
    expect(model.ready).toBe(true);
  });

  it("has no notes by default", () => {
    expect(joinGuestModel(ready).micNotes).toEqual([]);
  });

  it("shows Joining… and no reason while joining", () => {
    expect(joinGuestModel({ ...ready, joining: true }).primary).toEqual({
      label: "Joining…",
      reason: null,
      busy: true,
    });
  });
});

describe("joinProducerModel", () => {
  it("needs only a name", () => {
    expect(joinProducerModel({ name: "" }).primary).toEqual({
      label: "Join to listen",
      reason: "Add your name first",
      busy: false,
    });
    const model = joinProducerModel({ name: "Rosa" });
    expect(model.ready).toBe(true);
    expect(model.primary.reason).toBeNull();
  });

  it("busy while joining", () => {
    expect(
      joinProducerModel({ name: "Rosa", joining: true }).primary.busy,
    ).toBe(true);
  });
});

describe("declinedPeek", () => {
  const { wait, reconnecting } = DECLINED_TEXT.guest;
  it.each([
    [{ kind: "waiting", host: "Maya" }, null],
    [{ kind: "countdown", secondsLeft: 3 }, wait],
    [{ kind: "live", take: 1, clockSec: 5 }, wait],
    [{ kind: "paused", clockSec: 5 }, wait],
    [{ kind: "saving", savedPeople: 1, totalPeople: 2 }, wait],
    [{ kind: "saved" }, wait],
    [{ kind: "reconnecting", paused: false, clockSec: 43 }, reconnecting],
  ] as const)("holds a guest's %j with %s", (phase, reason) => {
    expect(declinedPeek(phase, "guest").disabledReason).toBe(reason);
  });

  it.each([
    { kind: "waiting", host: "Maya" },
    { kind: "countdown", secondsLeft: 3 },
    { kind: "live", take: 1, clockSec: 5 },
    { kind: "paused", clockSec: 5 },
    { kind: "saving", savedPeople: 1, totalPeople: 2 },
    { kind: "saved" },
    { kind: "reconnecting", paused: false, clockSec: 43 },
  ] as const)("never holds a producer's %j", (phase) => {
    expect(declinedPeek(phase, "producer").disabledReason).toBeNull();
  });

  it("says the producer is not in the room, with the way in", () => {
    expect(DECLINED_TEXT.producer).toEqual({
      line: "You're not in the room yet. You won't be recorded.",
      join: "Join to listen",
      label: "Not in the room",
      glyph: "headphones",
    });
  });
});

describe("joinGuestModel blocker and notes", () => {
  it("puts a storage blocker first, before a missing name and mic", () => {
    const model = joinGuestModel({
      name: "",
      mic: { status: "idle" },
      headphones: "off",
      headphonesRule: "required",
      blocker: { text: "Storage is off.", action: { label: "Retry" } },
    });
    expect(model.rows.map((row) => row.key)).toEqual([
      "storage",
      "name",
      "mic",
      "headphones",
    ]);
    expect(model.rows[0]).toMatchObject({
      state: "failed",
      detail: "Storage is off.",
      action: { label: "Retry", name: "Retry", kind: "blocker" },
    });
    expect(model.next).toBe("storage");
    expect(model.ready).toBe(false);
    expect(model.primary.reason).toBe("Fix storage first");
  });

  it("runs a blocker without an action as a check in progress", () => {
    const model = joinGuestModel({
      ...ready,
      blocker: { text: "Checking this device…" },
    });
    expect(first(model.rows)).toMatchObject({ state: "running" });
    expect(first(model.rows).action).toBeUndefined();
    expect(model.primary.reason).toBe("Wait for the storage check first");
  });

  it("titles a storage blocker the browser can never pass in prose, with the step as its detail", () => {
    const model = joinGuestModel({
      ...ready,
      blocker: { text: "Use another browser.", unavailable: true },
    });
    expect(first(model.rows)).toMatchObject({
      state: "unavailable",
      title: "This browser can't record.",
      detail: "Use another browser.",
    });
    expect(first(model.rows).action).toBeUndefined();
    expect(model.primary.reason).toBe("This browser can't record");
    expect(STORAGE_BLOCKED_TEXT.line).not.toMatch(/recorded in full quality/);
  });

  it("says the host can see a blocked device only when the room told this page so", () => {
    expect(storageSeenLine(undefined)).toBeNull();
    expect(storageSeenLine("Maya Okafor")).toBe(
      "Maya can see that this browser can't record.",
    );
    expect(storageSeenLine("  ")).toBe(
      "The host can see that this browser can't record.",
    );
  });

  it("adds no row without a blocker", () => {
    expect(joinGuestModel(ready).rows.map((row) => row.key)).toEqual([
      "name",
      "mic",
      "headphones",
    ]);
  });

  it("carries the lost detail onto the mic row", () => {
    const model = joinGuestModel({
      ...ready,
      mic: { status: "lost", detail: "Microphone disconnected." },
    });
    expect(model.rows[1]).toMatchObject({
      state: "failed",
      detail: "Microphone disconnected.",
    });
    expect(model.primary.reason).toBe("Reconnect your microphone first");
  });

  it("lists the caller's notes before too loud and low space", () => {
    const model = joinGuestModel({
      ...ready,
      mic: { ...ready.mic, clipped: true },
      lowStorage: true,
      micNotes: ["Your saved microphone isn't available."],
    });
    expect(model.micNotes.map((note) => note.text)).toEqual([
      "Your saved microphone isn't available.",
      "Too loud. Move back a little.",
      "Low space on this device. Close other tabs.",
    ]);
  });
});

describe("joinGuestModel while the input switches", () => {
  it("holds Join until the picked input opens", () => {
    const model = joinGuestModel({
      name: "Maya",
      headphones: "on",
      headphonesRule: "required",
      mic: { status: "ready", input: "Headset", level: 0, switching: true },
    });
    expect(model.ready).toBe(false);
    expect(model.primary.reason).toBe("Wait for your microphone first");
  });
});

describe("joinFocus", () => {
  it("puts a mouse on a first visit in the name field", () => {
    expect(joinFocus("name", "fine")).toEqual({ kind: "name-field" });
  });

  it("puts a touch screen on the name row, not the field", () => {
    expect(joinFocus("name", "coarse")).toEqual({ kind: "row", step: "name" });
  });

  it("goes to the first unmet row once the name is known", () => {
    expect(joinFocus("mic", "fine")).toEqual({ kind: "row", step: "mic" });
  });

  it("goes to the storage row before the name", () => {
    expect(joinFocus("storage", "fine")).toEqual({
      kind: "row",
      step: "storage",
    });
  });

  it("goes to the primary only when every row is done", () => {
    expect(joinFocus(null, "coarse")).toEqual({ kind: "primary" });
  });
});

describe("micRow while the browser asks", () => {
  it("keeps Allow microphone, busy, while the browser asks", () => {
    expect(micRow({ status: "prompting" })).toEqual({
      key: "mic",
      state: "running",
      title: "Microphone",
      detail: "Waiting for your browser…",
      action: {
        label: "Allow microphone",
        name: "Allow microphone",
        kind: "allow",
        busy: true,
      },
    });
  });
});

describe("micRow when the browser stays silent", () => {
  const slow = micRow({ status: "prompting", slow: true });

  it("tells the guest to check the prompt and offers Retry, not busy", () => {
    expect(slow).toEqual({
      key: "mic",
      state: "needs-you",
      title: "Microphone",
      detail: "Still waiting. Check your browser's permission prompt.",
      action: { label: "Retry", name: "Retry microphone", kind: "retry" },
    });
  });

  it("keeps the primary waiting on the browser", () => {
    const model = joinGuestModel({
      name: "Jon",
      mic: { status: "prompting", slow: true },
      headphones: "on",
      headphonesRule: "required",
    });
    expect(model.rows[1]).toEqual(slow);
    expect(model.primary.reason).toBe("Answer your browser first");
    expect(model.next).toBe("mic");
    expect(model.ready).toBe(false);
  });
});

describe("joinGuestModel headphones rule", () => {
  const base = {
    name: "Jon",
    mic: { status: "ready", input: "MacBook Mic", level: 0.3 },
  } as const;

  it("asks a phone guest to answer before Join, with no note", () => {
    const model = joinGuestModel({
      ...base,
      headphones: "unset",
      headphonesRule: "choice",
    });
    expect(model.next).toBe("headphones");
    expect(model.ready).toBe(false);
    expect(model.primary.reason).toBe("Say if you're wearing headphones first");
    expect(model.headphonesNote).toBeNull();
  });

  it("lets a phone guest join without headphones and says what that costs", () => {
    const model = joinGuestModel({
      ...base,
      headphones: "off",
      headphonesRule: "choice",
    });
    expect(model.ready).toBe(true);
    expect(model.next).toBeNull();
    expect(model.headphonesNote).toEqual({
      tone: "warning",
      text: "Others may hear their own echo and be heard in your recording. Keep your volume low.",
    });
  });

  it("gives a phone guest wearing headphones no note", () => {
    const model = joinGuestModel({
      ...base,
      headphones: "on",
      headphonesRule: "choice",
    });
    expect(model.ready).toBe(true);
    expect(model.headphonesNote).toBeNull();
  });

  it.each(["unset", "off"] as const)(
    "keeps the gate on a laptop that says %s",
    (headphones) => {
      const model = joinGuestModel({
        ...base,
        headphones,
        headphonesRule: "required",
      });
      expect(model.ready).toBe(false);
      expect(model.primary.reason).toBe("Put on headphones first");
      expect(model.headphonesNote).toBeNull();
    },
  );
});

describe("mediaServerLine (#6557)", () => {
  it("names the media server and the host, and keeps the recording out of it", () => {
    expect(mediaServerLine("Maya Okafor")).toBe(
      "While you're in the room, the room's live audio goes through Cloudflare, the media server Maya's room uses. It's encrypted end to end, so Cloudflare can't hear it. Your full-quality recording never goes through the media server.",
    );
    expect(mediaServerLine("Maya Okafor", true)).toBe(
      "While you're in the room, the room's live audio and video go through Cloudflare, the media server Maya's room uses. They're encrypted end to end, so Cloudflare can't see or hear them. Your full-quality recording never goes through the media server.",
    );
    expect(mediaServerLine("")).toContain("the host's room uses");
  });
});

describe("liveLockLine (#6557)", () => {
  it("tells a guest they can still record, and what would let them hear the room", () => {
    expect(liveLockLine("unsupported", "guest")).toBe(
      "You won't hear the room in this browser. You can still record. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    expect(liveLockLine("no-link-keys", "guest")).toBe(
      "This link is incomplete, so you won't hear the room. You can still record. Ask the host for the link again.",
    );
  });

  it("leaves recording out of a producer's, who isn't recorded", () => {
    expect(liveLockLine("unsupported", "producer")).toBe(
      "You won't hear the room in this browser. To hear it, update this browser or switch to a current Chrome, Edge, Firefox or Safari.",
    );
    expect(liveLockLine("no-link-keys", "producer")).toBe(
      "This link is incomplete, so you won't hear the room. Ask the host for the link again.",
    );
  });
});

describe("joinHeadline with shared first names", () => {
  const here = (given: string, name = given) => ({
    person: { name, colorIndex: 0 },
    given,
  });

  it("adds a last initial only where first names collide", () => {
    expect(
      joinHeadline([here("Ava Smith"), here("Ava Jones"), here("Ben Ode")]),
    ).toBe("Ava S., Ava J. and Ben are here");
  });

  it("falls back to the room's labels when the names are the same", () => {
    expect(joinHeadline([here("Ava"), here("Ava", "Ava (2)")])).toBe(
      "Ava and Ava (2) are here",
    );
    expect(
      joinHeadline([here("Ava Smith"), here("Ava Smith", "Ava Smith (2)")]),
    ).toBe("Ava Smith and Ava Smith (2) are here");
  });

  it.each(["Ava (2)", "Ava (1990)"])(
    "keeps %s whole beside another Ava",
    (other) => {
      expect(joinHeadline([here(other), here("Ava")])).toBe(
        `${other} and Ava are here`,
      );
    },
  );
});

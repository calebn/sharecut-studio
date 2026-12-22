import { describe, expect, it } from "vitest";
import { sortNotes } from "../system/notesRailModel";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { noteItems } from "./noteItems";

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});
const guest = recordParticipant({ participant_id: "p_g", display_name: "Bo" });

const comment = (id: string, author: string, body: string) => ({
  id,
  take_index: 0,
  recording_ms: 1000,
  pressed_wall_ms: 0,
  author,
  body,
});

describe("noteItems own comments", () => {
  const snapshot = recordSnapshot({
    participants: [host, guest],
    comments: [
      comment("1", "p_host", "Retake this"),
      comment("2", "p_g", "Okay"),
      comment("3", "gone", "Who am I"),
    ],
  });

  it("marks only the viewer's own comments when told who the viewer is", () => {
    expect(noteItems(snapshot, "p_host").map((item) => item.mine)).toEqual([
      true,
      false,
      false,
    ]);
  });

  it("guard: leaves mine unset without a viewer id", () => {
    expect(noteItems(snapshot).map((item) => item.mine)).toEqual([
      undefined,
      undefined,
      undefined,
    ]);
  });

  it("guard: marks nothing as mine when the viewer is not in the participants", () => {
    const items = noteItems(snapshot, "p_missing");
    expect(items.map((item) => item.mine)).toEqual([false, false, false]);
  });

  it("does not take a guest who shares the host's name for the host", () => {
    const twin = recordParticipant({
      participant_id: "p_twin",
      display_name: "Hana",
    });
    const items = noteItems(
      recordSnapshot({
        participants: [host, twin],
        comments: [comment("1", "p_twin", "Hi")],
      }),
      "p_host",
    );
    expect(items[0]?.mine).toBe(false);
  });
});

describe("noteItems across takes", () => {
  const at = (id: string, take_index: number, recording_ms: number) => ({
    ...comment(id, "p_g", id),
    take_index,
    recording_ms,
  });

  it("names each row's take once the room lists more than one take", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        comments: [at("a", 0, 42_000), at("b", 1, 10_000)],
      }),
    );
    expect(items.map((item) => [item.take, item.time])).toEqual([
      [1, "0:42"],
      [2, "0:10"],
    ]);
  });

  it("guard: leaves the take off while every comment is from one take", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        comments: [at("a", 1, 42_000), at("b", 1, 10_000)],
      }),
    );
    expect(items.map((item) => item.take)).toEqual([undefined, undefined]);
  });

  it("names the take once a second take has started, before it has a comment", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        take_index: 1,
        comments: [at("a", 0, 42_000)],
      }),
    );
    expect(items.map((item) => item.take)).toEqual([1]);
  });
});

describe("noteItems visibility", () => {
  const row = (
    id: string,
    body: string,
    visibility?: "everyone" | "hosts" | null,
  ) => ({
    ...comment(id, "p_host", body),
    visibility,
  });

  it("maps explicit comment.visibility and falls back to guests_see_notes when omitted or null", () => {
    const offSnap = recordSnapshot({
      participants: [host, guest],
      guests_see_notes: false,
      comments: [
        row("e", "To everyone", "everyone"),
        row("h", "To hosts", "hosts"),
        row("u", "Unpinned", undefined),
        row("n", "Null visibility", null),
        row("m", "Marker", "hosts"),
      ],
    });
    expect(
      noteItems(offSnap, "p_host").map((i) =>
        i.kind === "note" ? i.visibility : undefined,
      ),
    ).toEqual(["everyone", "hosts", "hosts", "hosts", undefined]);

    const onSnap = recordSnapshot({
      ...offSnap,
      guests_see_notes: true,
    });
    expect(
      noteItems(onSnap, "p_host").map((i) =>
        i.kind === "note" ? i.visibility : undefined,
      ),
    ).toEqual(["everyone", "hosts", "everyone", "everyone", undefined]);
  });
});

describe("noteItems author.id and created_ns seq", () => {
  it("populates author.id from participant_id or fallback author string and maps created_ns to seq", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        comments: [
          { ...comment("1", "p_host", "First"), created_ns: 100 },
          { ...comment("2", "gone", "Fallback"), created_ns: 200 },
          { ...comment("3", "p_g", "Marker"), created_ns: 300 },
        ],
      }),
      "p_host",
    );
    expect(items.map((item) => item.author)).toEqual([
      { id: "p_host", name: "Hana", colorIndex: 0 },
      { id: "gone", name: "gone" },
      { id: "p_g", name: "Bo", colorIndex: 1 },
    ]);
    expect(items.map((item) => item.seq)).toEqual([100, 200, 300]);
  });

  it("sorts shuffled equal-time comments deterministically by created_ns", () => {
    const items = noteItems(
      recordSnapshot({
        participants: [host, guest],
        comments: [
          {
            ...comment("c", "p_g", "Third"),
            recording_ms: 5000,
            created_ns: 30,
          },
          {
            ...comment("a", "p_host", "First"),
            recording_ms: 5000,
            created_ns: 10,
          },
          {
            ...comment("b", "p_g", "Second"),
            recording_ms: 5000,
            created_ns: 20,
          },
        ],
      }),
    );
    expect(sortNotes(items).map((item) => item.id)).toEqual(["a", "b", "c"]);
  });
});

describe("noteItems authors who share a name", () => {
  it("names the author by the room's label", () => {
    const [note] = noteItems(
      recordSnapshot({
        participants: [{ ...guest, display_label: "Bo (2)" }],
        comments: [comment("1", "p_g", "Okay")],
      }),
    );
    expect(note?.author.name).toBe("Bo (2)");
  });
});

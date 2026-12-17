import type { RoomPhase } from "./roomPhase";

export type GoneCheckPerson = {
  role: "host" | "guest" | "producer";
  you?: boolean;
  presence: string;
};

/** Producers listen; everyone else is recorded. */
export const isRecorded = (person: Pick<GoneCheckPerson, "role">): boolean =>
  person.role !== "producer";

/**
 * For a host who can invite: a guest who declined frees their place, and so does one who
 * left before the take, but a guest who drops during or after a take keeps their tile.
 */
export const isGone = (person: GoneCheckPerson, phase: RoomPhase): boolean =>
  !person.you &&
  (person.presence === "declined" ||
    (person.presence === "left" &&
      (phase.kind === "waiting" ||
        phase.kind === "countdown" ||
        phase.kind === "preroll")));

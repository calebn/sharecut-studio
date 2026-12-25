import { useEffect, useEffectEvent, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import type { SessionClient } from "../types/session";
import { roleBubbleUp } from "../utils/roleBubble";
import { isGuestClientId } from "./followSync";
import { type PersonIdentity, selectPersonIdentities } from "./personIdentity";
import { sessionClientList } from "./roster";
import { useLivePresenceClients } from "./useLivePresenceClients";

/** A person gone for less than this (a reload, a dropped socket) never left. */
const LEAVE_GRACE_MS = 5_000;

type Person = { name: string; clientIds: string[] };
/** `quiet` is read when they go, so a skipped leave is never spoken later. */
type Known = Person & { goneAt: number | null; quiet: boolean };

type Watch = {
  projectPath: string;
  /** False until a roster has been read silently: at first, and after a reconnect. */
  settled: boolean;
  people: Map<string, Known>;
};

/**
 * The remote roster as people. The local owner's tabs are this person, so a
 * host hears none of them. An agent's connections under one name are one agent.
 * A guest tab is a person, as its face is.
 */
function peopleOf(
  others: readonly SessionClient[],
  identities: ReadonlyMap<string, PersonIdentity>,
  localClientId: string,
): Map<string, Person> {
  const hostIsSelf = !isGuestClientId(localClientId);
  const out = new Map<string, Person>();
  for (const client of others) {
    const kind = client.access?.kind;
    if (kind === "host" && hostIsSelf) continue;
    const shared = kind === "host" || kind === "agent";
    const name =
      (shared ? client.seat?.base : undefined) ??
      identities.get(client.client_id)?.srName;
    if (!name) continue;
    let key = client.client_id;
    if (kind === "host") key = "host";
    else if (kind === "agent") key = `agent:${name}`;
    const person = out.get(key);
    if (person) person.clientIds.push(client.client_id);
    else out.set(key, { name, clientIds: [client.client_id] });
  }
  return out;
}

/** Deliver never speaks background changes, and a role bubble owns the status slot. */
function isQuiet(): boolean {
  return useDawStore.getState().stage === "deliver" || roleBubbleUp();
}

function speak(lines: readonly string[]): void {
  if (!lines.length || isQuiet()) return;
  useDawStore.getState().announceStatus(lines.join(". "), { toast: false });
}

/**
 * Says "<name> joined" and "<name> left" once for each change of the episode
 * roster, under the names the faces show. A join is spoken at once, a leave
 * after `LEAVE_GRACE_MS`.
 */
function useRosterJoinAnnouncements(): void {
  const clients = useDawStore((s) => sessionClientList(s.sessionClients));
  const identities = useDawStore(selectPersonIdentities);
  const localClientId = useDawStore((s) => s.localClientId);
  const live = useDawStore((s) => s.sessionRosterLive);
  const projectPath = useDawStore((s) => s.projectPath);
  const { others } = useLivePresenceClients(clients, localClientId);
  const watch = useRef<Watch>({
    projectPath,
    settled: false,
    people: new Map(),
  });

  const observe = useEffectEvent(() => {
    if (watch.current.projectPath !== projectPath) {
      watch.current = { projectPath, settled: false, people: new Map() };
    }
    const { people, settled } = watch.current;
    if (!live || !localClientId) {
      // Offline, the roster only goes stale: hold what was last known.
      watch.current.settled = false;
      for (const person of people.values()) person.goneAt = null;
      return;
    }
    const present = peopleOf(others, identities, localClientId);
    const joined: string[] = [];
    for (const [key, person] of present) {
      if (settled && !people.has(key)) joined.push(`${person.name} joined`);
      people.set(key, { ...person, goneAt: null, quiet: false });
    }
    for (const [key, person] of people) {
      if (present.has(key) || person.goneAt !== null) continue;
      person.goneAt = Date.now();
      person.quiet = isQuiet();
    }
    watch.current.settled = true;
    speak(joined);
  });

  const flushLeaves = useEffectEvent(() => {
    const { followedLeftClientId } = useDawStore.getState();
    const left: string[] = [];
    for (const [key, person] of watch.current.people) {
      if (person.goneAt === null) continue;
      if (Date.now() - person.goneAt < LEAVE_GRACE_MS) continue;
      watch.current.people.delete(key);
      // Ending Follow already said the leader left.
      const said =
        person.quiet ||
        (followedLeftClientId !== null &&
          person.clientIds.includes(followedLeftClientId));
      if (!said) left.push(`${person.name} left`);
    }
    speak(left);
  });

  useEffect(() => {
    observe();
    let timer: number | undefined;
    const arm = () => {
      const goneAt = [...watch.current.people.values()].flatMap((p) =>
        p.goneAt === null ? [] : [p.goneAt],
      );
      if (!goneAt.length) return;
      const due = Math.min(...goneAt) + LEAVE_GRACE_MS;
      timer = window.setTimeout(
        () => {
          flushLeaves();
          arm();
        },
        Math.max(0, due - Date.now()),
      );
    };
    arm();
    return () => window.clearTimeout(timer);
  }, [others, identities, localClientId, live, projectPath]);
}

/** Draws nothing. A component, so a roster update re-renders only this. */
export function RosterJoinAnnouncements(): null {
  useRosterJoinAnnouncements();
  return null;
}

import { useEffect, useEffectEvent, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import type { SessionClient } from "../types/session";
import { roleBubbleUp } from "../utils/roleBubble";
import { isGuestClientId } from "./followSync";
import { type PersonIdentity, selectPersonIdentities } from "./personIdentity";
import { sessionClientList } from "./roster";
import { useLivePresenceClients } from "./useLivePresenceClients";

const LEAVE_GRACE_MS = 5_000;

type Person = { name: string; clientIds: string[] };
type Known = Person & { goneAt: number | null; quietWhenGone: boolean };

type Watch = {
  projectPath: string;
  hasBaseline: boolean;
  people: Map<string, Known>;
};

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

function isQuiet(): boolean {
  return useDawStore.getState().stage === "deliver" || roleBubbleUp();
}

function forgetFollowLeft(clientIds: readonly string[]): void {
  const said = useDawStore.getState().followedLeftClientIds;
  const rest = said.filter((id) => !clientIds.includes(id));
  if (rest.length !== said.length) {
    useDawStore.setState({ followedLeftClientIds: rest });
  }
}

function speak(lines: readonly string[]): void {
  if (!lines.length || isQuiet()) return;
  useDawStore.getState().announceStatus(lines.join(". "), { toast: false });
}

export function RosterJoinAnnouncements(): null {
  const clients = useDawStore((s) => sessionClientList(s.sessionClients));
  const identities = useDawStore(selectPersonIdentities);
  const localClientId = useDawStore((s) => s.localClientId);
  const live = useDawStore((s) => s.sessionRosterLive);
  const projectPath = useDawStore((s) => s.projectPath);
  const followedLeft = useDawStore((s) => s.followedLeftClientIds);
  const { others } = useLivePresenceClients(clients, localClientId);
  const watch = useRef<Watch>({
    projectPath,
    hasBaseline: false,
    people: new Map(),
  });

  const observe = useEffectEvent(() => {
    if (watch.current.projectPath !== projectPath) {
      watch.current = { projectPath, hasBaseline: false, people: new Map() };
    }
    const { people, hasBaseline } = watch.current;
    if (!live || !localClientId) {
      watch.current.hasBaseline = false;
      for (const person of people.values()) person.goneAt = null;
      return;
    }
    const present = peopleOf(others, identities, localClientId);
    const joined: string[] = [];
    for (const [key, person] of present) {
      const known = people.get(key);
      const followSaidLeft = person.clientIds.some((id) =>
        followedLeft.includes(id),
      );
      // Follow has already said "left", so even a return within the grace is news.
      if (
        hasBaseline &&
        (!known || (followSaidLeft && known.goneAt !== null))
      ) {
        joined.push(`${person.name} joined`);
      }
      forgetFollowLeft(person.clientIds);
      people.set(key, { ...person, goneAt: null, quietWhenGone: false });
    }
    for (const [key, person] of people) {
      if (present.has(key) || person.goneAt !== null) continue;
      person.goneAt = Date.now();
      person.quietWhenGone = isQuiet();
    }
    watch.current.hasBaseline = true;
    speak(joined);
  });

  const flushLeaves = useEffectEvent(() => {
    const { followedLeftClientIds } = useDawStore.getState();
    const left: string[] = [];
    for (const [key, person] of watch.current.people) {
      if (person.goneAt === null) continue;
      if (Date.now() - person.goneAt < LEAVE_GRACE_MS) continue;
      watch.current.people.delete(key);
      const alreadySaid =
        person.quietWhenGone ||
        person.clientIds.some((id) => followedLeftClientIds.includes(id));
      forgetFollowLeft(person.clientIds);
      if (!alreadySaid) left.push(`${person.name} left`);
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
  }, [others, identities, localClientId, live, projectPath, followedLeft]);
  return null;
}

import {
  isObservingClient,
  remotePlayheadSec,
} from "../../presence/followSync";
import { planGoTo } from "../../presence/goToPlan";
import type { PersonIdentity } from "../../presence/personIdentity";
import { unknownPerson } from "../../presence/personNames";
import { clientStage, presenceStage } from "../../presence/presenceStage";
import type { PresenceViewer } from "../../presence/usePresenceViewer";
import { stageLabel } from "../../system/verbs";
import type { SessionClient } from "../../types/session";
import type { StageId } from "../../types/stage";
import { formatTimeShort } from "../../utils/time";

export type { PresenceViewer };

export type PersonCard = {
  id: string;
  name: string;
  srName: string;
  colorIndex: number;
  agent: boolean;
  roleId: PersonIdentity["roleId"];
  roleLabel: string | null;
  parts: readonly string[];
  srParts: readonly string[];
  badge: StageId | null;
  goTo: boolean;
  /** A Go to row kept on screen that has nowhere to go. */
  nowhere: boolean;
  following: boolean;
  left: boolean;
};

export function personCard(
  client: SessionClient,
  people: ReadonlyMap<string, PersonIdentity>,
  viewer: PresenceViewer | undefined,
  followingClientId: string | null,
  departed?: PersonIdentity,
): PersonCard {
  const self = people.get(client.client_id) ?? unknownPerson(client.client_id);
  const stage = clientStage(client);
  const leaderId = client.meta?.following;
  const duration = viewer?.durationSec ?? Number.NaN;
  const sec = isObservingClient(client)
    ? null
    : remotePlayheadSec(client, duration);
  const where = (leader: string | undefined) => [
    stage ? stageLabel(stage) : null,
    leaderId
      ? `Following ${leader ?? "someone"}`
      : sec === null
        ? null
        : formatTimeShort(sec),
  ];
  const present = (part: string | null): part is string => part !== null;
  const leader = leaderId
    ? (people.get(leaderId) ??
      (departed?.id === leaderId ? departed : undefined))
    : undefined;
  const parts = where(leader?.name).filter(present);
  const srParts = where(leader?.srName).filter(present);
  const plan = viewer
    ? planGoTo(client, viewer.caps, duration, viewer.stage)
    : null;
  return {
    id: client.client_id,
    name: self.name,
    srName: self.srName,
    colorIndex: client.meta?.color_index ?? 0,
    agent: client.role === "agent",
    roleId: self.roleId,
    roleLabel: self.roleLabel,
    parts,
    srParts,
    badge: viewer ? presenceStage(client, viewer.stage) : null,
    goTo: Boolean(plan?.moves),
    nowhere: false,
    following: followingClientId === client.client_id,
    left: false,
  };
}

export function leftCard(card: PersonCard): PersonCard {
  return {
    ...card,
    parts: ["Left"],
    srParts: ["Left"],
    badge: null,
    left: true,
  };
}

function withRole(card: PersonCard, rest: readonly string[]): string[] {
  return card.roleLabel === null ? [...rest] : [card.roleLabel, ...rest];
}

export function cardLabel(card: PersonCard): string {
  return [card.srName, ...withRole(card, card.srParts)].join(", ");
}

export function cardTitle(card: PersonCard): string {
  return [card.name, ...withRole(card, card.parts)].join(", ");
}

export function cardWhere(card: PersonCard): string {
  return withRole(card, card.parts).join(" · ");
}

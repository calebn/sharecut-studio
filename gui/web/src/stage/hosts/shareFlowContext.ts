import { createContext, useContext } from "react";
import type {
  RecordOpts,
  ShareChoices,
  ShareCopiedKey,
  ShareCopyKind,
  ShareCreateOptions,
  ShareCreateRecovery,
  ShareLinkWarning,
} from "../../stages/deliver/shareLogic";
import type { HostShareQrResponse, HostShareRow } from "../../types/shares";
import type { TunnelStatus } from "../../types/tunnel";

export type ShareFlow = {
  /** Every host share row of the open project, as last listed. */
  rows: readonly HostShareRow[];
  /** False until the first list of this project answers. */
  loaded: boolean;
  /** True while the last list failed, until a list answers. */
  listFailed: boolean;
  choices: ShareChoices;
  setChoices: (next: ShareChoices) => void;
  /** One action runs at a time; a second is dropped while this is true. */
  busy: boolean;
  creatingReview: boolean;
  listenAction?: "making" | "updating" | null;
  pausingToken?: string | null;
  recovery: ShareCreateRecovery;
  /** The choices of the create that needs Refresh mix: the row that asked shows "Make a mix to share". */
  refreshFor: { choices: ShareChoices; listen: boolean } | null;
  error: string | null;
  status: string | null;
  /** The note about the link just made: not set up, or slow audio from cloud storage. */
  linkWarning: ShareLinkWarning | null;
  copiedKey: ShareCopiedKey | null;
  blockedKey: ShareCopiedKey | null;
  /** Online sharing state, polled while Deliver or the Invite sheet shows; null without the `tunnel.status` feature or when unreachable. */
  tunnel: TunnelStatus | null;
  /** The status is being polled and is unread, or unreadable: its absence says nothing about the host. */
  tunnelPending: boolean;
  /** The last status read failed (or two in a row after an answer): the line says so instead of staying silent. */
  tunnelUnreadable: boolean;
  /** Lists the project's links again. The flow calls it as Deliver or the Invite sheet shows. */
  reload: () => void;
  /** Makes the link the choices say (or `override`, for the listen link) and copies or shares it. Call it from the click so the copy keeps its user gesture. */
  create: (override?: ShareChoices, createOptions?: ShareCreateOptions) => void;
  /** Refreshes the mix after a refused create, then makes one more create with the choices now shown. */
  refreshMix: () => void;
  copy: (
    kind: ShareCopyKind,
    token: string,
    label: string,
    text: string | null,
  ) => void;
  share: (
    kind: ShareCopyKind,
    token: string,
    label: string,
    text: string | null,
  ) => void;
  stop: (token: string, focus?: () => HTMLElement | null) => boolean;
  pause?: (token: string, paused: boolean) => boolean;
  updateListen?: (
    token: string,
    options?: { openBench?: boolean; focusReturn?: () => HTMLElement | null },
  ) => boolean;
  createRecord: (options?: RecordOpts) => void;
  replaceInvite: (sourceToken: string) => void;
  endRoom: (sessionId: string, focus?: () => HTMLElement | null) => boolean;
  /** Ends a record room and settles with the outcome; it needs no visit to the links. */
  endRoomAsync: (sessionId: string) => Promise<EndResult>;
  /** Loads a verified HTTPS QR code and reachability check for an existing share. */
  loadQr?: (token: string) => Promise<HostShareQrResponse>;
};

/** How ending a room went. A refusal changed nothing; a failure left the room as it was or mid-way, with its message. */
export type EndResult =
  | { status: "ended" }
  | { status: "refused"; reason: string }
  | { status: "failed"; message: string };

/** Why a second change to the links is refused while one runs. */
export const ANOTHER_CHANGE = "Another change to the links is still running.";

export const Flow = createContext<ShareFlow | null>(null);

export function useShareFlow(): ShareFlow {
  const flow = useContext(Flow);
  if (!flow) {
    throw new Error("useShareFlow needs a ShareFlowProvider above it.");
  }
  return flow;
}

import type { OutputVerbId } from "../../stages/deliver/outputLogic";
import {
  LISTEN_CHOICES,
  type ShareOptions,
  shareRowsOf,
} from "../../stages/deliver/shareLogic";
import type { ShareFlow } from "./shareFlowContext";

export function shareOptionsOf(
  flow: ShareFlow,
  host: {
    /** Why sharing is unavailable (the command's reason). */
    blockedReason?: string;
    onOpenRecord?: () => void;
  },
): ShareOptions {
  return {
    rows: flow.rows,
    loaded: flow.loaded,
    listFailed: flow.listFailed,
    choices: flow.choices,
    onChoices: flow.setChoices,
    busy: flow.busy,
    creatingReview: flow.creatingReview,
    recovery: flow.recovery,
    refreshFor: flow.refreshFor,
    error: flow.error,
    status: flow.status,
    linkWarning: flow.linkWarning,
    copiedKey: flow.copiedKey,
    blockedKey: flow.blockedKey,
    tunnel: flow.tunnel,
    tunnelPending: flow.tunnelPending,
    tunnelUnreadable: flow.tunnelUnreadable,
    blockedReason: host.blockedReason,
    onCreate: flow.create,
    onRefreshMix: flow.refreshMix,
    onCopy: flow.copy,
    onStop: flow.stop,
    onCreateRecord: flow.createRecord,
    onReplaceInvite: flow.replaceInvite,
    onEndRoom: flow.endRoom,
    onOpenRecord: host.onOpenRecord,
  };
}

/** The Deliver rail's Listen link verbs, as the Listen link row does them. */
export function listenVerbOf(options: ShareOptions, reload: () => void) {
  return (id: OutputVerbId) => {
    switch (id) {
      case "retry-links":
        return reload();
      case "refresh-mix":
        return options.onRefreshMix();
      case "copy-listen-link": {
        const { listen } = shareRowsOf(options.rows);
        if (listen) options.onCopy("link", listen.token, "Link", listen.url);
        else options.onCreate(LISTEN_CHOICES);
      }
    }
  };
}

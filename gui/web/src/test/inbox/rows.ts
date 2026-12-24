/** Inbox rows as the screen gets them, for tests and stories. */

import type { InboxItem } from "../../record/inbox/inbox";
import {
  COPY_SAVED,
  COPY_UPLOADING,
  COPY_WAITING_PICKUP,
} from "../../record/inbox/receipt";

export function inboxRow(over: Partial<InboxItem> = {}): InboxItem {
  return {
    segmentKey: "s/p/0/0/abc",
    attemptId: "attempt-1",
    takeIndex: 0,
    segmentIndex: 0,
    kind: "keeper",
    wavByteLength: 5_000_044,
    withdrawPending: false,
    receipt: {
      phase: "waiting_for_host",
      text: COPY_WAITING_PICKUP,
      bytesStaged: 0,
      offersLocalSave: true,
      offersRetry: false,
      hint: "",
    },
    ...over,
  };
}

export const uploadingReceipt: InboxItem["receipt"] = {
  phase: "uploading",
  text: COPY_UPLOADING,
  bytesStaged: 2_000_000,
  offersLocalSave: false,
  offersRetry: false,
  hint: "",
};

export const savedReceipt: InboxItem["receipt"] = {
  phase: "saved",
  text: COPY_SAVED,
  bytesStaged: 0,
  offersLocalSave: false,
  offersRetry: false,
  hint: "",
};

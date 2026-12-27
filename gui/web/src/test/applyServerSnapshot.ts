import { applyDocumentSnapshot } from "../document/applyDocumentUpdate";
import { wireSnapshot } from "./wireWords";

/** `applyDocumentSnapshot` as it receives a server's reply. */
export const applyServerSnapshot: typeof applyDocumentSnapshot = (snap, opts) =>
  applyDocumentSnapshot(wireSnapshot(snap), opts);

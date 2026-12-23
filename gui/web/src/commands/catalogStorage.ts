import type { CommandDef } from "./types";

export const STORAGE_OPEN_COMMAND: CommandDef = {
  id: "storage.open",
  category: "ui",
  label: "Storage",
  keywords: ["bucket", "backup", "copy", "originals", "s3", "disk space"],
  when: "canManageProjects",
  notes:
    "Host-only sheet for the open episode, from Settings: where originals are kept, Copy now, Get originals back, and this computer's buckets",
};

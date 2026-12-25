import type { CommandDef } from "./types";

export const STORAGE_COMMANDS: Record<string, CommandDef> = {
  "storage.open": {
    id: "storage.open",
    category: "ui",
    label: "Storage",
    keywords: ["bucket", "backup", "copy", "originals", "s3", "disk space"],
    when: "canManageProjects",
    notes:
      "Host-only sheet for the open episode, from Settings: where originals are kept, Copy now, Free up space, Get originals back, and this computer's buckets",
  },
};

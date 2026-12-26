import { isTauri } from "@tauri-apps/api/core";

/** How a host gets to a finished file: a browser downloads it, the app shows it in its folder. */
export type FileAccess = "download" | "reveal";

export function hostFileAccess(): FileAccess {
  return isTauri() ? "reveal" : "download";
}

import { isTauri } from "@tauri-apps/api/core";

/** How a host gets to a finished file: a browser downloads it, the app shows it in its folder. */
export type FileAccess = "download" | "reveal";

export function hostFileAccess(): FileAccess {
  return isTauri() ? "reveal" : "download";
}

/** Whether this page runs on the host computer, whose file manager it can open. */
export function onHostComputer(): boolean {
  return (
    isTauri() ||
    ["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname)
  );
}

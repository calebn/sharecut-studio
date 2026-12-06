import { invoke, isTauri } from "@tauri-apps/api/core";
import { useEffect } from "react";
import { executePointerCommand } from "../commands/pointer";
import { registerProjectMediaCommands } from "../commands/projectMedia";
import { useDawStore } from "../state/dawStore";
import { toastCopy } from "../utils/toastCatalog";
import {
  drainOpenProjectQueue,
  OPEN_PROJECT_FILE_EVENT,
  takeBootProjectFile,
} from "./openProjectFile";

type OpenProjectFileWindow = Window & {
  __sharecutOpenProjectFile?: (path: string) => void;
};

function openProjectFile(path: string): void {
  if (useDawStore.getState().projectPath === path) {
    useDawStore.getState().announceStatus(toastCopy("project.alreadyOpen"));
    return;
  }
  void executePointerCommand("project.open", { path });
}

/** Opens .sharecut files the desktop app hands over: at launch, or while it runs. */
export function OpenProjectFileHost() {
  useEffect(() => {
    if (!isTauri()) return;
    let mounted = true;
    // The host mounts before Home or the editor register their commands; registering is idempotent.
    registerProjectMediaCommands();
    const openIfNonEmpty = (raw: unknown) => {
      const trimmed = typeof raw === "string" ? raw.trim() : "";
      if (trimmed) openProjectFile(trimmed);
    };
    const hostWindow = window as OpenProjectFileWindow;
    hostWindow.__sharecutOpenProjectFile = openIfNonEmpty;
    const drain = () => {
      for (const path of drainOpenProjectQueue()) openProjectFile(path);
    };
    const boot = takeBootProjectFile();
    if (boot) openProjectFile(boot);
    drain();
    window.addEventListener(OPEN_PROJECT_FILE_EVENT, drain);
    void invoke<string | null>("take_pending_project_file_cmd")
      .then((pending) => {
        if (!mounted) return;
        openIfNonEmpty(pending);
      })
      .catch(() => undefined);
    return () => {
      mounted = false;
      window.removeEventListener(OPEN_PROJECT_FILE_EVENT, drain);
      if (hostWindow.__sharecutOpenProjectFile === openIfNonEmpty) {
        delete hostWindow.__sharecutOpenProjectFile;
      }
    };
  }, []);
  return null;
}

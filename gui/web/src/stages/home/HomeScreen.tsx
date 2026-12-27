import { isTauri } from "@tauri-apps/api/core";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  createEpisodeProject,
  duplicateRecentProject,
  forgetRecentProject,
  listRecentProjects,
  openEpisodeProject,
  pickEpisodeProject,
  type RecentProject,
  revealRecentProject,
} from "../../api";
import { runPointerCommand } from "../../commands/pointer";
import { registerDawCommands } from "../../commands/register";
import { desktopCloseGuardArmed } from "../../desktop/useDesktopCloseGuard";
import { FeedbackToast } from "../../feedback/FeedbackToast";
import { HelpHost } from "../../home/HelpHost";
import { usePointerType } from "../../hooks/usePointerType";
import { useWindowFileDrop } from "../../hooks/useWindowFileDrop";
import { pickAudioFiles } from "../../ingest/ingestFiles";
import { KitLibrary, useKitLibrary } from "../../kits";
import { ModelsSheet, useModels, versionProblemSentence } from "../../models";
import {
  SegmentLibrary,
  SegmentLibrarySheet,
  useSegmentLibrary,
} from "../../segments";
import { SettingsHost } from "../../settings/SettingsHost";
import { CommandPalette } from "../../stage/dialogs/CommandPalette";
import { HostMcpDialog } from "../../stage/dialogs/HostMcpDialog";
import { useShellAttributes } from "../../stage/frame/useShellAttributes";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import { BundleImportHost } from "../../system/importSheet/BundleImportHost";
import type { ProjectCardData } from "../../system/ProjectCard";
import { StatusLiveRegion } from "../../ui/StatusLiveRegion";
import {
  ApiError,
  openPathFailure,
  PROJECT_VERSION_NEWER_CODE,
  PROJECT_VERSION_UNSUPPORTED_CODE,
} from "../../utils/apiError";
import {
  countHomeVisit,
  dismissHomeScreenHint,
  homeScreenHintDue,
  readHomeScreenEnv,
} from "../../utils/homeScreenHint";
import { writeOpenIntent } from "../../utils/openIntent";
import {
  EPISODE_PROJECT_FILENAME,
  RETIRED_PROJECT_FILENAME,
} from "../../utils/projectFile";
import { OPEN_OTHER_QUERY_PARAM, projectUrl } from "../../utils/projectUrl";
import { carryStagePrefs, removeStagePrefs } from "../../utils/stagePref";
import { getTab, removeTab, setTab } from "../../utils/tabStorage";
import { applySoundScanStart } from "../prepare/applySoundScanStart";
import { HomeView } from "./HomeView";
import { homeFiles, runHomeFileImport } from "./homeImport";
import {
  bundleToGet,
  cardsOf,
  downloadTotals,
  episodeNameFromFiles,
  importingLine,
  notAudioLine,
  setupOf,
  toolsMissing,
  toolsUnsupportedSentence,
  untitledEpisodeName,
  waitingForSetupCount,
} from "./homeModel";
import { NOT_AN_EPISODE, type OpenOtherProps } from "./OpenOther";
import { CHECKING_GIVE_UP_MS } from "./SetupCard";
import { useHeldTotals } from "./useHeldTotals";
import { useHomeKeys } from "./useHomeKeys";
import { useSecondsLeft } from "./useSecondsLeft";

export const SETUP_DISMISSED_KEY = "sharecut.setup.notNow";

const SWITCH_BLOCKED =
  "Return to the recording project and stop the room before switching projects.";
const NOT_OPENED = "That episode didn't open. Try again.";
const NOT_STARTED = "The episode didn't start. Try again.";
const BUSY = "Finish the current step first.";
const NO_TOOLS =
  "Audio tools are missing, so an episode can't start yet. Set them up above, then try again.";
const NO_TOOLS_DESKTOP =
  "Audio tools are missing, so an episode can't start yet. Use Check again in Get ShareCut ready, then try again.";
const NO_FILE_MANAGER = "This computer couldn't open its file manager.";
const NOT_REVEALED = "Studio couldn't show that folder. Try again.";
const NOT_DUPLICATED = "That episode didn't copy. Try again.";
const FOLDER_MOVED =
  "That episode's folder has moved. Use Find… on its card to choose the new folder, or remove the card.";
const FOLDER_MOVED_NO_PICKER =
  "That episode's folder has moved. Remove the card.";
const COPY_NAME_RESERVED =
  "Windows can't use this episode's name for a folder. Rename the episode, then copy it.";
const NOT_REMOVED = "That episode is still listed. Try again.";
const DUPLICATING = "Copying the episode…";
const OPENING = "Opening…";
const STARTING = "Starting an episode…";
const NO_PICKER =
  "Type the moved folder's path in the field, then press Open. It replaces this card.";
const NOT_AN_EPISODE_CODES = new Set([
  "project_path_invalid",
  "project_not_found",
  "project_file_missing",
]);

const OLD_FILENAME_CODE = "project_old_filename";
const OLD_FILENAME = `Studio couldn't update this episode's old file name. In its folder, rename ${RETIRED_PROJECT_FILENAME} to ${EPISODE_PROJECT_FILENAME}, then open it again.`;

const NAME_RESERVED_CODE = "project_name_reserved";

function startFailure(error: unknown, name: string): string {
  if (error instanceof ApiError && error.code === NAME_RESERVED_CODE) {
    return `Windows can't use "${name}" as a folder name. Rename the file and drop it again.`;
  }
  return NOT_STARTED;
}

function revealFailure(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === "reveal_unavailable") return NO_FILE_MANAGER;
    if (NOT_AN_EPISODE_CODES.has(error.code ?? "")) return FOLDER_MOVED;
  }
  return NOT_REVEALED;
}

function duplicateFailure(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.code === NAME_RESERVED_CODE) return COPY_NAME_RESERVED;
    if (NOT_AN_EPISODE_CODES.has(error.code ?? "")) return FOLDER_MOVED;
  }
  return NOT_DUPLICATED;
}

function navigateToProject(path: string): true {
  window.location.assign(projectUrl(window.location.href, path));
  return true;
}

/** A server refusal that names its own fix: the version of the file, not a fault to retry. */
const VERSION_REFUSAL_CODES = new Set([
  PROJECT_VERSION_NEWER_CODE,
  PROJECT_VERSION_UNSUPPORTED_CODE,
]);
const GENERIC_OPEN_CODES = new Set(["project_open_failed", "network_error"]);
const READABLE_MESSAGE_MAX = 240;

/** The server's own words, only when they are a short sentence with no path in it. */
function readableServerMessage(error: ApiError): string | null {
  const text = error.message.trim();
  if (!text || text.length > READABLE_MESSAGE_MAX) return null;
  if (/[\\/]/.test(text)) return null;
  return text;
}

/** Plain words with a fix for a failed open; a coded server message shows when it reads as plain words. */
function openFailure(error: unknown): string {
  if (error instanceof ApiError && error.code === OLD_FILENAME_CODE) {
    return OLD_FILENAME;
  }
  const pathFailure = openPathFailure(error);
  if (pathFailure) return pathFailure;
  if (error instanceof ApiError && NOT_AN_EPISODE_CODES.has(error.code ?? "")) {
    return NOT_AN_EPISODE;
  }
  if (error instanceof ApiError && error.code) {
    const coded =
      VERSION_REFUSAL_CODES.has(error.code) ||
      (error.status === 400 && !GENERIC_OPEN_CODES.has(error.code));
    return coded ? (readableServerMessage(error) ?? NOT_OPENED) : NOT_OPENED;
  }
  return NOT_OPENED;
}

async function forgetReplaced(
  replaces: string | undefined,
  opened: string,
): Promise<void> {
  if (replaces && replaces !== opened) {
    try {
      await forgetRecentProject(replaces);
      carryStagePrefs(replaces, opened);
      removeStagePrefs(replaces);
    } catch {
      /* best effort cleanup for stale card */
    }
  }
}

function wantsPathField(): boolean {
  return (
    new URLSearchParams(window.location.search).get(OPEN_OTHER_QUERY_PARAM) ===
    "1"
  );
}

type RecentsRead = {
  reload: number;
  recents: RecentProject[] | null;
  loadFailed: boolean;
};

export function HomeScreen() {
  useShellAttributes("home");
  const models = useModels();
  const [reload, setReload] = useState(0);
  const [read, setRead] = useState<RecentsRead>({
    reload,
    recents: null,
    loadFailed: false,
  });
  if (read.reload !== reload) {
    setRead({ ...read, reload, loadFailed: false });
  }
  const { recents, loadFailed } = read;
  const listReads = useRef(0);
  const readsBeforeRemoval = useRef(0);
  const removalRefresh = useRef<{
    reload: number;
    id: string;
    resolve: (result: "restored" | "done") => void;
  } | null>(null);

  const [now, setNow] = useState(() => new Date());
  const [notice, setNotice] = useState<string | undefined>();
  const [working, setWorking] = useState<string | undefined>();
  const [cancelWorking, setCancelWorking] = useState<
    (() => void) | undefined
  >();
  const [busyId, setBusyId] = useState<string | undefined>();
  const [pathMode, setPathMode] = useState(wantsPathField);
  const [path, setPath] = useState("");
  const [pathError, setPathError] = useState<string | undefined>();
  const [replacing, setReplacing] = useState<string | undefined>();
  const [setupDismissed, setSetupDismissed] = useState(
    () => getTab(SETUP_DISMISSED_KEY) === "1",
  );
  const [hintShown, setHintShown] = useState(() =>
    homeScreenHintDue(readHomeScreenEnv(), countHomeVisit()),
  );
  const { mcpOpen, modelsOpen, libraryOpen, announcement, announcementSeq } =
    useDaw((s) => ({
      mcpOpen: s.chrome.hostMcpDialogOpen,
      modelsOpen: s.chrome.modelsSheetOpen,
      libraryOpen: s.chrome.segmentLibraryOpen,
      announcement: s.statusAnnouncement,
      announcementSeq: s.statusAnnouncementSeq,
    }));
  const {
    setHostMcpDialogOpen,
    setHelpDialogOpen,
    setModelsSheetOpen,
    setSegmentLibraryOpen,
  } = useDawStore.getState();
  const segments = useSegmentLibrary();
  const hosted = useDawStore((s) => s.guestMode === null);
  const kits = useKitLibrary(hosted);
  const openPalette = useDawStore.getState().setCommandPaletteOpen;
  const busy = useRef(false);
  usePointerType();

  useEffect(() => {
    registerDawCommands();
  }, []);

  const hasActiveEpisode = recents
    ? waitingForSetupCount(recents) > 0 ||
      recents.some(({ chip }) => chip.state === "running")
    : false;
  useEffect(() => {
    const controller = new AbortController();
    let timer: number | undefined;
    if (removalRefresh.current && removalRefresh.current.reload < reload) {
      removalRefresh.current.resolve("done");
      removalRefresh.current = null;
    }
    const finishRemovalRefresh = (recents: RecentProject[] | null) => {
      const pending = removalRefresh.current;
      if (pending?.reload !== reload) return;
      removalRefresh.current = null;
      pending.resolve(
        recents?.some((entry) => entry.path === pending.id)
          ? "restored"
          : "done",
      );
    };
    const refresh = () => {
      window.clearTimeout(timer);
      listReads.current += 1;
      const mine = listReads.current;
      void listRecentProjects(controller.signal)
        .then((recents) => {
          if (controller.signal.aborted) return;
          if (mine <= readsBeforeRemoval.current) {
            refresh();
            return;
          }
          setRead((current) =>
            current.reload === reload ? { ...current, recents } : current,
          );
          setNow(new Date());
          finishRemovalRefresh(recents);
        })
        .catch(() => {
          if (!controller.signal.aborted) {
            setRead((current) =>
              current.reload === reload
                ? { ...current, loadFailed: true }
                : current,
            );
            finishRemovalRefresh(null);
          }
        })
        .finally(() => {
          if (hasActiveEpisode && !controller.signal.aborted)
            timer = window.setTimeout(refresh, 5000);
        });
    };
    refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [reload, hasActiveEpisode]);

  useEffect(() => {
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      busy.current = false;
      setWorking(undefined);
      setCancelWorking(undefined);
      setBusyId(undefined);
      setReload((n) => n + 1);
    };
    window.addEventListener("pageshow", restored);
    return () => window.removeEventListener("pageshow", restored);
  }, []);

  /** One action at a time, and none while a recording would be left behind. */
  const guarded = useCallback(
    async (
      run: () => Promise<boolean | undefined>,
      onError: (error: unknown) => void,
      label?: string,
      cardId?: string,
    ) => {
      if (busy.current) {
        setNotice(BUSY);
        return;
      }
      if (desktopCloseGuardArmed()) {
        setNotice(SWITCH_BLOCKED);
        return;
      }
      busy.current = true;
      setNotice(undefined);
      setWorking(label);
      setBusyId(cardId);
      let leaving = false;
      try {
        leaving = (await run()) === true;
      } catch (error: unknown) {
        onError(error);
      } finally {
        if (!leaving) {
          busy.current = false;
          setWorking(undefined);
          setCancelWorking(undefined);
          setBusyId(undefined);
        }
        setNotice((now) => (now === BUSY ? undefined : now));
      }
    },
    [],
  );

  const open = useCallback(
    (
      target: string,
      stage?: ProjectCardData["stage"],
      replaces?: string,
      fromField = false,
    ) =>
      guarded(
        async () => {
          const out = await openEpisodeProject(target, replaces);
          await forgetReplaced(replaces, out.project_path);
          if (fromField) setReplacing(undefined);
          if (stage) writeOpenIntent(out.project_path, { stage });
          return navigateToProject(out.project_path);
        },
        (error) => {
          const message = openFailure(error);
          if (fromField) setPathError(message);
          else setNotice(message);
        },
        OPENING,
        fromField ? undefined : target,
      ),
    [guarded],
  );

  const pick = useCallback(
    (replaces?: string) => {
      return guarded(
        async () => {
          const picked = await pickEpisodeProject();
          if ("project_path" in picked) {
            const out = await openEpisodeProject(picked.project_path, replaces);
            await forgetReplaced(replaces, out.project_path);
            return navigateToProject(out.project_path);
          }
          if ("unavailable" in picked && picked.unavailable) {
            if (replaces) setNotice(NO_PICKER);
            setReplacing(replaces);
            setPathMode(true);
            return;
          }
          if (picked.detail) setNotice(picked.detail);
          return undefined;
        },
        (error) => setNotice(openFailure(error)),
        OPENING,
      );
    },
    [guarded],
  );

  const desktop = isTauri() && !models.onPhone;
  let noToolsNotice = toolsUnsupportedSentence(models);
  if (toolsMissing(models)) {
    const problem = models.tools.versionProblem;
    if (desktop) {
      noToolsNotice = NO_TOOLS_DESKTOP;
    } else if (problem) {
      noToolsNotice = versionProblemSentence(problem, {
        onPhone: models.onPhone,
      });
    } else {
      noToolsNotice = NO_TOOLS;
    }
  }

  const startFromFiles = useCallback(
    (files: File[]) => {
      if (files.length > 0 && noToolsNotice !== null) {
        setNotice(noToolsNotice);
        return Promise.resolve();
      }
      const { audio, leftOut } = homeFiles(files, models.video);
      if (audio.length === 0) {
        setNotice(notAudioLine(files, models.video));
        return Promise.resolve();
      }
      const name = episodeNameFromFiles(audio, new Date());
      return guarded(
        () =>
          runHomeFileImport(
            audio,
            name,
            {
              setWorking,
              setCancelWorking,
              setNotice,
              reloadRecents: () => setReload((n) => n + 1),
              navigate: navigateToProject,
            },
            leftOut,
          ),
        (error) => setNotice(startFailure(error, name)),
        importingLine(audio.length),
      );
    },
    [guarded, models.video, noToolsNotice],
  );

  const onImport = useCallback(() => {
    if (noToolsNotice !== null) {
      setNotice(noToolsNotice);
      return;
    }
    void pickAudioFiles(true).then((files) => {
      if (files.length > 0) void startFromFiles(files);
    });
  }, [startFromFiles, noToolsNotice]);

  const onRecord = useCallback(() => {
    if (noToolsNotice !== null) {
      setNotice(noToolsNotice);
      return;
    }
    void guarded(
      async () => {
        const created = await createEpisodeProject(
          "",
          untitledEpisodeName(new Date()),
        );
        await applySoundScanStart(created.project_path);
        writeOpenIntent(created.project_path, {
          stage: "record",
          autoRoom: true,
        });
        return navigateToProject(created.project_path);
      },
      () => setNotice(NOT_STARTED),
      STARTING,
    );
  }, [guarded, noToolsNotice]);

  const reveal = useCallback(async (id: string) => {
    try {
      await revealRecentProject(id);
    } catch (error) {
      const message = revealFailure(error);
      setNotice(message);
      if (message === FOLDER_MOVED) setReload((n) => n + 1);
    }
  }, []);

  const duplicate = useCallback(
    (id: string) =>
      guarded(
        async () => {
          await duplicateRecentProject(id);
          setReload((n) => n + 1);
          return undefined;
        },
        (error) => {
          const message = duplicateFailure(error);
          setNotice(message);
          if (message === FOLDER_MOVED) setReload((n) => n + 1);
        },
        DUPLICATING,
      ),
    [guarded],
  );

  const recentsRef = useRef(recents);
  useEffect(() => {
    recentsRef.current = recents;
  }, [recents]);
  const reloadRef = useRef(reload);
  useEffect(() => {
    reloadRef.current = reload;
  }, [reload]);
  const removedSeq = useRef(0);
  const [removed, setRemoved] = useState<
    { text: string; seq: number; reload: number } | undefined
  >();
  // The "Removed from list" line is spoken once: it goes at the next remove,
  // when Recent reloads, or after a few seconds, so it never lingers.
  const removedLine =
    removed && removed.reload === reload
      ? { text: removed.text, seq: removed.seq }
      : undefined;
  // Keyed on the sequence number, so re-binding the line to a new reload keeps its timer.
  const removedSeqNow = removed?.seq;
  useEffect(() => {
    if (removedSeqNow === undefined) return;
    const timer = window.setTimeout(() => setRemoved(undefined), 6000);
    return () => window.clearTimeout(timer);
  }, [removedSeqNow]);

  const remove = useCallback(async (id: string) => {
    const name = recentsRef.current?.find((entry) => entry.path === id)?.name;
    setNotice(undefined);
    setRemoved(undefined);
    const dropCard = () =>
      setRead((current) =>
        current.recents
          ? {
              ...current,
              recents: current.recents.filter((entry) => entry.path !== id),
            }
          : current,
      );
    dropCard();
    // A list that was asked for before the card went still has it.
    readsBeforeRemoval.current = listReads.current;
    try {
      await forgetRecentProject(id);
      readsBeforeRemoval.current = listReads.current;
      dropCard();
      removeStagePrefs(id);
      if (name)
        setRemoved({
          text: `Removed from list: ${name}.`,
          seq: ++removedSeq.current,
          reload: reloadRef.current,
        });
      return "done" as const;
    } catch {
      setNotice(NOT_REMOVED);
      // This reload only restores the card. A later removal's line is still current, so it
      // moves to the new reload instead of being wiped by it.
      const next = reloadRef.current + 1;
      reloadRef.current = next;
      setRemoved((current) =>
        current && current.reload === next - 1
          ? { ...current, reload: next }
          : current,
      );
      removalRefresh.current?.resolve("done");
      return new Promise<"restored" | "done">((resolve) => {
        removalRefresh.current = { reload: next, id, resolve };
        setReload(next);
      });
    }
  }, []);

  const drop = useWindowFileDrop(true, (files) => void startFromFiles(files));

  useHomeKeys({
    onImport,
    onRecord,
    onOpenOther: () => (models.canPickFolder ? void pick() : undefined),
    onPalette: () => openPalette(true),
  });

  const transfer = useHeldTotals(downloadTotals(models.downloads));
  const secondsLeft = useSecondsLeft(
    transfer?.bytes ?? null,
    transfer?.total ?? null,
  );
  const setup = setupOf(models, secondsLeft, transfer);
  const getReady = useCallback(
    () => void models.download(bundleToGet(models.models)),
    [models],
  );
  const hideSetup =
    setupDismissed &&
    setup?.state !== "downloading" &&
    setup?.state !== "failed" &&
    setup?.state !== "tools-missing" &&
    setup?.state !== "tools-unsupported";
  const dismissSetup = useCallback(() => {
    setTab(SETUP_DISMISSED_KEY, "1");
    setSetupDismissed(true);
  }, []);
  const reopenSetup = useCallback(() => {
    removeTab(SETUP_DISMISSED_KEY);
    setSetupDismissed(false);
  }, []);
  const checking = setup?.state === "checking";
  const [checkingLong, setCheckingLong] = useState(false);
  useEffect(() => {
    if (!checking) return;
    const timer = window.setTimeout(
      () => setCheckingLong(true),
      CHECKING_GIVE_UP_MS,
    );
    return () => {
      window.clearTimeout(timer);
      setCheckingLong(false);
    };
  }, [checking]);
  const waiting = recents ? waitingForSetupCount(recents) : 0;
  const setupLine =
    setupDismissed &&
    waiting > 0 &&
    (setup?.state === "needed" ||
      setup?.state === "check-error" ||
      (checking && checkingLong))
      ? { count: waiting }
      : null;

  const projects = useMemo(
    () => (recents ? cardsOf(recents, now) : []),
    [recents, now],
  );
  let phase: "loading" | "error" | "empty" | "ready" = "loading";
  if (recents) phase = recents.length ? "ready" : "empty";
  else if (loadFailed) phase = "error";
  const [libraryPinned, setLibraryPinned] = useState(false);
  const [homeRowLayout, setHomeRowLayout] = useState(false);
  const libraryGate =
    phase === "ready" ||
    phase === "error" ||
    (phase === "empty" && (segments.rows?.length ?? 0) > 0);
  if (libraryGate && !libraryPinned) setLibraryPinned(true);
  const showLibrary = libraryGate || libraryPinned;

  const openOther: Omit<OpenOtherProps, "onChooseFolder"> = {
    mode: pathMode ? "path" : "picker",
    path,
    error: pathError,
    defaultOpen: pathMode,
    onClose: () => setReplacing(undefined),
    onPathChange: (value) => {
      setPath(value);
      setPathError(undefined);
    },
    onSubmit: () => {
      const folder = path.trim();
      if (folder) void open(folder, undefined, replacing, true);
      else setPathError("Type or paste the path to the episode folder.");
    },
  };

  return (
    <BundleImportHost segments={segments} kits={kits} listening={!libraryOpen}>
      <HomeView
        phase={phase}
        projects={projects}
        setup={
          hideSetup
            ? null
            : setup?.state === "tools-missing"
              ? { ...setup, desktop, onPhone: models.onPhone }
              : setup
        }
        setupLine={setupLine}
        showInstallHint={hintShown}
        dropActive={drop.active}
        dropCount={drop.count}
        autoFocusPrimary
        notice={
          !models.canPickFolder && notice === FOLDER_MOVED
            ? FOLDER_MOVED_NO_PICKER
            : notice
        }
        working={working}
        onCancelWorking={cancelWorking}
        busyId={busyId}
        removedAnnouncement={removedLine}
        canOpenOther={models.canPickFolder}
        openOther={openOther}
        onRetryLoad={() => setReload((n) => n + 1)}
        library={
          showLibrary
            ? (layout) => (
                <>
                  <SegmentLibrary library={segments} layout={layout} />
                  <KitLibrary
                    library={kits}
                    segments={segments}
                    omitWhenEmpty
                  />
                </>
              )
            : undefined
        }
        onOpenProject={(id, stage) => void open(id, stage)}
        onFindProject={models.canPickFolder ? (id) => void pick(id) : undefined}
        onRevealProject={(id) => void reveal(id)}
        onDuplicateProject={(id) => void duplicate(id)}
        onRemoveProject={remove}
        onImport={onImport}
        onRecord={onRecord}
        onOpenOther={() => void pick()}
        onGetReady={getReady}
        onChooseModels={() => setModelsSheetOpen(true)}
        onCancelSetup={() => void models.cancel()}
        onRetrySetup={() =>
          setup?.state === "check-error" ||
          setup?.state === "checking" ||
          setup?.state === "tools-missing"
            ? void models.refresh()
            : getReady()
        }
        onDismissSetup={dismissSetup}
        onReopenSetup={reopenSetup}
        onDismissHint={() => {
          dismissHomeScreenHint();
          setHintShown(false);
        }}
        onSettings={() => runPointerCommand("settings.open")}
        onConnectAgent={() => setHostMcpDialogOpen(true)}
        onHelp={() => setHelpDialogOpen(true, "menu")}
        onNarrowChange={setHomeRowLayout}
      />
      <CommandPalette scope="home" homeRowLayout={homeRowLayout} />
      <HostMcpDialog
        open={mcpOpen}
        onClose={() => setHostMcpDialogOpen(false)}
        hasProject={false}
      />
      <ModelsSheet
        open={modelsOpen}
        onClose={() => setModelsSheetOpen(false)}
      />
      <SegmentLibrarySheet
        library={segments}
        kits={kits}
        open={libraryOpen}
        onClose={() => setSegmentLibraryOpen(false)}
      />
      <HelpHost />
      <SettingsHost />
      <FeedbackToast />
      <StatusLiveRegion message={announcement} seq={announcementSeq} />
    </BundleImportHost>
  );
}

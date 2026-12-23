import { fileURLToPath } from "node:url";
import { normalizePath, type Plugin, type Rolldown } from "vite";

/**
 * Every file the page can start or load later, in the order a shared module is given
 * away: a module belongs with the first of its users. A new `import()` of a big screen
 * belongs here.
 */
const LOADED = {
  app: "main.tsx",
  room: "record/GuestRoomApp.tsx",
  home: "stages/home/HomeScreen.tsx",
  studio: "dawApp.tsx",
  hostStudio: "hostDawApp.tsx",
  review: "stage/hosts/ReviewHost.tsx",
  edit: "stage/edit/EditWorkspace.tsx",
  prepare: "stage/hosts/PrepareStage.tsx",
  record: "stage/hosts/RecordStage.tsx",
  deliver: "stage/hosts/DeliverStage.tsx",
  guestDeliver: "stage/hosts/GuestDeliver.tsx",
  videoStudio: "panels/VideoStudio.tsx",
} as const;
type Loaded = keyof typeof LOADED;

const moduleId = (path: string) =>
  normalizePath(fileURLToPath(new URL(`../src/${path}`, import.meta.url)));

/** The script files a screen starts with, its own and all it imports. */
function filesOf(path: string, bundle: Rolldown.OutputBundle) {
  const id = moduleId(path);
  const chunks = Object.values(bundle).filter((c) => c.type === "chunk");
  const byName = new Map(chunks.map((c) => [c.fileName, c]));
  const own = chunks.find((c) => c.moduleIds.includes(id));
  if (!own)
    throw new Error(`${path} is not in the build. Update stageGroups.ts.`);
  const files = new Set([own]);
  for (const file of files)
    for (const next of file.imports) {
      const chunk = byName.get(next);
      if (chunk) files.add(chunk);
    }
  return files;
}

/** Which screens use each module. */
export type ModuleUsers = Map<string, Set<Loaded>>;

/**
 * Notes which screens use each module in a build without groups. There the bundler has
 * already dropped what a screen imports and never uses, which an import list can't tell.
 */
export function noteModuleUsers(users: ModuleUsers): Plugin {
  return {
    name: "note-module-users",
    generateBundle(_options, bundle) {
      for (const [name, path] of Object.entries(LOADED))
        for (const file of filesOf(path, bundle))
          for (const module of file.moduleIds) {
            const known = users.get(module) ?? new Set();
            users.set(module, known.add(name as Loaded));
          }
    },
  };
}

/** The screens a guest on a review link can open, or fetches ahead. */
const VIEWER: readonly Loaded[] = [
  "studio",
  "review",
  "edit",
  "prepare",
  "deliver",
  "guestDeliver",
  "videoStudio",
];

/** The file for a module with these users; null leaves it in its one user's own file. */
export function sharedFileFor(all: ReadonlySet<Loaded>): string | null {
  const users = new Set(all);
  // The host's studio is the studio and more, so it adds no other place to load from.
  if (users.has("studio")) users.delete("hostStudio");
  if (users.has("app")) return "app";
  if (users.size < 2) return null;
  if (users.has("room") && users.has("home")) return "pages-shared";
  if (!users.has("home") && !VIEWER.some((viewer) => users.has(viewer)))
    return users.has("room") ? "recording-shared" : "host-shared";
  for (const page of ["room", "home", "studio", "review"] as const)
    if (users.has(page)) return `${page}-shared`;
  return "stages-shared";
}

/**
 * Joins shared modules into a few files. Left alone the bundler makes a small file for
 * each combination of stages, and two guests who open a link together then ask for more
 * files at once than the relay lets one link have in flight (24, `podcast_relay/limits.py`).
 */
export function stageGroups(users: ModuleUsers) {
  const studio = moduleId(LOADED.studio);
  return [
    {
      // The studio keeps a file of its own, because the browser tests hold it back by name.
      name: (id: string) =>
        id === studio ? "dawApp" : sharedFileFor(users.get(id) ?? new Set()),
    },
  ];
}

const MOST_FILES = 12;

/** Fails the build when a screen needs more script files than two guests at once can ask for. */
export function fewFilesPerScreen(): Plugin {
  return {
    name: "few-files-per-screen",
    generateBundle(_options, bundle) {
      const start = [
        ...filesOf(LOADED.app, bundle),
        ...filesOf(LOADED.studio, bundle),
      ];
      for (const [name, path] of Object.entries(LOADED)) {
        const files = new Set([...start, ...filesOf(path, bundle)]);
        if (files.size > MOST_FILES)
          this.error(
            `${name} needs ${files.size} script files, more than ${MOST_FILES}: ${[...files].map((f) => f.fileName).join(", ")}`,
          );
      }
    },
  };
}

import { fileURLToPath } from "node:url";
import { normalizePath, type Plugin } from "vite";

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
  review: "stage/hosts/ReviewHost.tsx",
  edit: "stage/edit/EditWorkspace.tsx",
  prepare: "stage/hosts/PrepareStage.tsx",
  record: "stage/hosts/RecordStage.tsx",
  deliver: "stage/hosts/DeliverStage.tsx",
  guestDeliver: "stage/hosts/GuestDeliver.tsx",
  videoStudio: "panels/VideoStudio.tsx",
} as const;
type Loaded = keyof typeof LOADED;

type ModuleGraph = {
  getModuleInfo: (id: string) => { importedIds: string[] } | null;
};

const moduleId = (path: string) =>
  normalizePath(fileURLToPath(new URL(`../src/${path}`, import.meta.url)));

function reach(path: string, graph: ModuleGraph): Set<string> {
  const root = moduleId(path);
  if (!graph.getModuleInfo(root))
    throw new Error(`${path} is not in the build. Update stageGroups.ts.`);
  const seen = new Set([root]);
  for (const id of seen)
    for (const next of graph.getModuleInfo(id)?.importedIds ?? [])
      seen.add(next);
  return seen;
}

/** The file for a module with these users; null leaves it in its one user's own file. */
export function sharedFileFor(users: ReadonlySet<Loaded>): string | null {
  if (users.has("app")) return "app";
  if (users.size < 2) return null;
  if (users.has("room") && users.has("home")) return "pages-shared";
  for (const page of ["room", "home", "studio", "review"] as const)
    if (users.has(page)) return `${page}-shared`;
  return "stages-shared";
}

/**
 * Joins shared modules into a few files. Left alone the bundler makes a small file for
 * each combination of stages, and two guests who open a link together then ask for more
 * files at once than the relay lets one link have in flight (24, `podcast_relay/limits.py`).
 */
export function stageGroups() {
  let users: Map<string, Set<Loaded>> | null = null;
  return [
    {
      name: (id: string, graph: ModuleGraph) => {
        if (!users) {
          users = new Map();
          for (const [name, path] of Object.entries(LOADED))
            for (const module of reach(path, graph)) {
              const known = users.get(module) ?? new Set();
              users.set(module, known.add(name as Loaded));
            }
        }
        return sharedFileFor(users.get(id) ?? new Set());
      },
    },
  ];
}

const MOST_FILES = 12;

/** Fails the build when a screen needs more script files than two guests at once can ask for. */
export function fewFilesPerScreen(): Plugin {
  return {
    name: "few-files-per-screen",
    generateBundle(_options, bundle) {
      const chunks = Object.values(bundle).filter((c) => c.type === "chunk");
      const byName = new Map(chunks.map((c) => [c.fileName, c]));
      const filesFor = (path: string) => {
        const id = moduleId(path);
        const own = chunks.find((c) => c.moduleIds.includes(id));
        const files = new Set(own ? [own.fileName] : []);
        for (const file of files)
          for (const next of byName.get(file)?.imports ?? []) files.add(next);
        return files;
      };
      const start = [...filesFor(LOADED.app), ...filesFor(LOADED.studio)];
      for (const [name, path] of Object.entries(LOADED)) {
        const files = new Set([...start, ...filesFor(path)]);
        if (files.size > MOST_FILES)
          this.error(
            `${name} needs ${files.size} script files, more than ${MOST_FILES}: ${[...files].join(", ")}`,
          );
      }
    },
  };
}

import type { FeedView, Known } from "../src/types/feedView";

function derived<T>(value: T): Known<T> {
  return { value, source: { kind: "derived", rule: "synthetic example" } };
}

function pinned<T>(value: T): Known<T> {
  return { value, source: { kind: "pinned", by: "person", drifted: false } };
}

export const readyPodcastListing: FeedView = {
  show: { kind: "ready", id: "synthetic-show" },
  channel: { "channel.title": pinned("The Long River") },
  item: {
    "item.title": derived("Nobody asked the river"),
    "item.intro": pinned(
      "Ana walks the old mill road with Mira to ask who decided where the river should go.",
    ),
    "item.pubDate": derived("2026-10-23T09:00:00Z"),
    "item.duration": derived(3120),
    "item.guid": {
      value: "synthetic-episode",
      source: { kind: "minted", at: "2026-10-23T09:00:00Z" },
    },
    "item.enclosure.url": pinned("Synthetic hosting address"),
  },
  sections: {
    art: derived({
      src: "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'%20viewBox='0%200%20240%20240'%3E%3Crect%20width='240'%20height='240'%20fill='%2314343b'/%3E%3C/svg%3E",
      alt: "Synthetic cover art",
    }),
    audio: derived({ mime: "audio/mpeg", bytes: 49_920_000 }),
    chapters: derived([
      { at: 0, title: "Cold open" },
      { at: 312.4, title: "The old mill" },
      { at: 1180, title: "What the river wanted" },
    ]),
    credits: derived([
      { name: "Ana Reyes", role: "host" },
      { name: "Mira Calder", role: "guest" },
    ]),
    transcripts: derived([
      { format: "SRT", language: "en" },
      { format: "VTT", language: "en" },
    ]),
    soundbites: derived([
      { title: "Nobody asked the river", start: 612, end: 653 },
      { title: "The boat was still there", start: 1840, end: 1868 },
    ]),
  },
  notesHtml: "<p>A walk along the old mill road.</p>",
  findings: [],
  file: "current",
};

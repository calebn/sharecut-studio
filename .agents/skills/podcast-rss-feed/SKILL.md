---
name: podcast-rss-feed
description: >-
  Read an episode's podcast listing (show notes, chapters, people, hosting
  address, what the RSS feed still needs) and write its intro line. Use when the
  user wants show notes, an episode description, the RSS item or feed XML, to
  set up or edit the podcast's show details, to write the feed file, or asks
  what is missing before publishing. Not chapter editing (use
  podcast-chapter-markers) or transcript exports (use podcast-transcript-workflow).
---

# Podcast listing

The listing is computed on every read from the project, `export/` and the episode's show. Episode edits are stored as pins on `episode.sharecut`; what every episode of a show shares is stored in the show's file (`~/.config/podcast_mcp/shows/<id>.yaml`). See [docs/podcast-feed.md](../../../docs/podcast-feed.md).

## Tools

| Tool | CLI | Use |
|------|-----|-----|
| `feed_read(project_path, view)` | `podcast feed show -p P [--json \| --xml \| --item \| --notes \| --check]` | `facts` (default) is JSON; `notes_html`, `item_xml`, `feed_xml` and `show` are the other views |
| `feed_set(project_path, field, value)` | `podcast feed set -p P KEY VALUE` | Pin one value. Empty or blank text unsets. A number or true/false is read as text |
| `feed_unset(project_path, field)` | `podcast feed unset -p P KEY` | Go back to the automatic value |
| `feed_write(project_path)` | `podcast feed write -p P` | Write `<name>.feed.xml` next to the exported audio. Refused while a blocker stands; a second call writes nothing. An agent's `feed_write` tool call waits for the host at either agent review setting; use the tool, not the CLI |
| | `podcast feed fields` | Every key, how it is edited and which feed tags it feeds |

Each episode edit is one undo step the host can reverse in Studio or the CLI; an agent's `feed_set` of an `item.*` key is held for the host at agent review `required` (applied at once at agent review `off`), and of `show` is held only when it links an existing show (creating a show is the host's). Show values (`channel.*`) are saved in the show file, are not part of the episode's history, and `feed_set` and `feed_unset` refuse them for an agent.

## Set up the show

Do this once per podcast, and only with the person's words for each value. Never invent a title, description, owner email or hosting address. An agent cannot set `channel.*` rows: the host sets them in Studio or with `podcast feed set`, and the agent sets `item.*` and links an existing `show` only (both wait for the host at agent review `required`).

1. `feed_read(project_path, "show")`. `kind: none` means no show yet: an agent cannot create one (a new name is refused with `actor_not_permitted`): ask the host to run `podcast feed set show NAME` or create it in Studio, then link it with `feed_set(project_path, "show", id)`; the link undoes with history. `kind: choose` lists the shows on this machine: ask which, then `feed_set(project_path, "show", id)`. `kind: ready` needs nothing.
2. Tell the host which rows the findings name, for the host to set, one each: `channel.description`, `channel.link`, `channel.category`, `channel.explicit`, `channel.author`, `channel.owner.name`, `channel.owner.email`, `channel.image` (an https address or a `.jpg` / `.png` path on this machine).
3. Ask where files will be hosted and have the host set `channel.mediaUrl` to the address with `{file}` where the file name goes, for example `https://cdn.example.com/show/{file}`.
   Use a public address and keep credentials with the hosting service. If the listing reports credentials in a saved address, replace or clear the named field before writing the feed.
4. Name the hosts the way they appear as speakers: the host runs `podcast feed set -p P "channel.person[Ana Reyes].role" host`, then `.href` or `.img` if the person gives them. A speaker who is not on the list is a guest.
5. Optional rows (`channel.funding`, `channel.license`, `channel.locked`, `channel.medium`, `item.funding` and the rest of `podcast feed fields`) are set only when the person asks for them.

Episode numbers are automatic: the first write of an episode's feed file takes the show's next number. Set `item.season` or `channel.season` only when the person gives one.

## Write the feed file

`feed_read` first. When no finding is a `blocker`, call `feed_write(project_path)`. At either agent review setting your call waits for the host (`pending_host_approval`): stop, do not retry, and do not say the file is written until the host approves. It answers at once when a write would change nothing. An export keeps the file current, except an export that runs at once for you: it writes no feed file, so call `feed_write` after it. A `blocker` names what is missing (the hosting address, an exported MP3, the show details); fix those, not the file. `file` in the view says `stale` when the file no longer matches the listing. A stored person role, group, picture or link (episode pin or host-list entry) or hand-written `channel.mediaUrl` pin that its rule refuses also blocks writing; fix it with `feed_set` or `feed_unset` on the key the blocker names (`feed_unset` of `channel.mediaUrl` also clears the stored hosting address). A host-list entry those tools cannot reach (odd name, such as one with `]`) gets only a warning, and a host-list value of the wrong kind makes the show file unreadable; both need a hand edit of the show file.

The feed includes the episode's existing VTT and SRT captions, followed by its nonempty canonical TXT export as `text/plain`. Generated show notes link to the first of those files that is available.

## Write the intro

The intro is the one value only a person or agent can supply. It leads the show notes and is Apple's episode description.

1. `feed_read(project_path)` and look at `item.intro`. If it is pending, read the chapters (`sections.chapters`), the people (`sections.credits`) and, when the transcript is the only source, `get_transcript` or `search_transcript_tool` for what the episode covers.
2. Write one or two plain sentences about this episode. No HTML, no markdown, no timestamps, no host or show name unless it matters to the topic. Keep it under about 300 characters.
3. `feed_set(project_path, "item.intro", text)`. At agent review `required` it waits for the host's approval in the Review Queue (it applies at once at agent review `off` (the default)), then shows as an agent pin so the person can see who wrote it and change it.
4. `feed_read(project_path, "notes_html")` to show the person the notes it produced. Tell them they can edit the intro or `feed_unset` it.

Do not set `item.notes` to write an intro: that pins the entire notes text and stops the chapters and credits updating. Use it only when the person asks for hand-written notes. For timestamped, transcript-grounded show-note bullets and explicit `"link in the notes"` callouts, use `podcast-show-notes` (`propose_grounded_copy_tool` / `decide_grounded_copy_tool`; not guest tools, an agent may propose and its decide call is refused): accepted bullets feed automatic show notes without overwriting pinned `item.intro` or `item.notes`.

## Read what is missing

`findings` lists blockers, warnings and info, each with the platform it protects and a `fix`:

- `edit`: a ready edit. Send it with `feed_set` or `feed_unset`.
- `input`: a value only the person can give for that key, such as the hosting address. Ask them, then `feed_set`.
- `command`: a step outside the listing, such as `export_episode`. Run the export (`export_audio_tool`) or tell the person.

A finding on `item.chapters` ("A chapter at 5:12 has no title", "2 chapters start at 0:12") has no fix. Run `list_chapters_tool`, then `update_chapter_tool` at the exact time to retitle or move the chapter to a free second, never into a held one (`chapter_time_taken`). Edit chapters, on each chapter finding in Checks and on the strip when one leads, opens the Chapters list (the Edit stage on a guest edit link) and is hidden on read-only links. For an untitled chapter pass its stored title (copy it from `list-chapters`; it is often empty) as `--title`. `podcast feed show` ends such a finding with the hint `podcast edit list-chapters --project <dir>, then podcast edit update-chapter --project <dir> --title '<title>' --at-time <seconds> and --new-title '<title>' or --new-time <seconds>`.

A pin with `drifted: true` means the automatic value changed after it was set (for example the chapters changed after the notes were pinned). Ask the person: keep theirs (`feed_set` the same value again) or take the new one (`feed_unset`).

## Do not edit here

Chapters, clips, speakers and transcripts are edited where they live (`add_chapter_tool`, the clip and speaker tools, the Transcript export). The listing only reads them. The guid, file size and duration are made or measured and cannot be set.

# Podcast listing

The podcast listing is how an episode looks in a podcast app and what its RSS feed says. Studio computes it on every read from the episode project, `export/`, and the episode's show; nothing derived is stored. `EpisodeProject.feed` holds only `show_id`, minted `guid` and `first_exported_at`, and `pins`. Shared show state lives in the show's YAML file (issue #2684).

## How a value is resolved

Each row of the field registry (`src/podcast_mcp/feed/fields.py`, `FIELDS`) resolves to a value (or `null`) and its source:

| Source | Meaning |
|---|---|
| `derived` | Computed from the project (e.g., title from project name). |
| `inherited` | Taken from the show until the episode sets its own. |
| `measured` | Read from an exported file (byte size, WAV duration). |
| `minted` | Created once on first feed write and kept (`guid`). |
| `pinned` | Set by a person, `agent`, or `guest`. `drifted` is true if the automatic value changed after pinning. |
| `pending` | Missing (`value: null`); carries `why` and a `fix` (`edit`, `input`, or `command`). |

`resolve(inputs, pins)` is pure and returns `FeedView`; `render(view)` builds XML. `FeedService` (`src/podcast_mcp/services/document/feed.py`) gathers inputs and is the sole entry point adapters call.

`gui/web/src/types/feedView.ts` declares the wire JSON contract that `FeedPanel` reads (`Show notes and feed` bench). `tests/fixtures/feed/feed_golden.json` holds shared `(view, fix) -> view` cases verified by both Vitest and `tests/test_feed_golden.py`.

## Pins and drift

A pin stores `{value, basis, by}`, where `basis` is a 16-character digest of the automatic value it replaced. On each read, a changed automatic value sets `drifted: true`, adds an `info` finding, and populates `driftDetail` (nothing about drift is stored).

- **Keep mine**: set the same value again to refresh `basis` and clear drift. **Use new**: unset the key to restore the automatic value.
- Blank or whitespace-only text unsets on every surface. Unsetting an already-empty key writes nothing. Unknown keys, or `item.person[Name].*` for a non-speaker, fail with `feed_field_unknown`.
- `item.notes` pins the entire show-notes text; unsetting restores live composition (intro, accepted highlights/links, chapters, credits, transcript link).
- **UTF-8 and surrogates**: Lone surrogates in values, `item.person[...]`/`channel.person[...]` keys, or show names are refused without quoting input (`feed_value_invalid`; `400` on `/api/feed/edit` and guest routes; `422` on `/api/document/command` payload validation for invalid keys). Stored lone surrogates from hand edits are ignored, raise a blocker without quoting the text, and block writing: repair show pins via `feed set`/`unset`, and remove broken `item.*` pins from `episode.sharecut` by hand (history snapshots cannot store lone surrogates). Surrogates in project names, clip titles, speakers, chapter titles, or show host-list/id fields are stripped (`clean_text`) on read and never block reading (a roster attribute empty after cleaning acts as unset). Control characters (including NUL) are accepted on set and stripped from notes and XML.
- **Document commands**: Episode edits go through `SetFeedField` and `ClearFeedField` (`FeedService` returns `FeedFieldPinResult {key, pinned}` for host/agent; guest document replies omit the result), giving one undo step and open-tab sync. Choosing or clearing `show` resolves/creates in `ShowStore` first, then runs `SetFeedShow`. Agents cannot create shows (`actor_not_permitted`); linking an existing show is held for host approval by default. An Editor share link can submit `item.*` pin commands; see [Guests](#guests).

## Fields

Chapters, transcripts, soundbites, and speakers are edited at their own surfaces, not in the listing. A speaker whose dialogue tracks are all muted is omitted unless `item.person[Name].exclude` is `false`. Renaming a speaker moves their `item.person[Name].*` pins unless another dialogue track uses the old or new name (case-insensitive) or the new name already holds any matching pin.

Per-person overrides use `item.person[Name].role|group|img|href|exclude` (`Name` as written, matching an episode speaker): `role` must be a Podcast Taxonomy role (any case, normalized lowercase); `group` is at most 128 characters. Unmatched speakers default to `guest` with a warning. Stored invalid `role`, `group`, `img`, or `href` values (episode pin or roster) are omitted from the listing, notes, and XML (the person remains with the roster/default value) and block `feed write` with a rule-naming blocker keyed by that attribute. Wrong-type episode pins block without naming a rule; wrong-type roster entries make the show file unreadable ([Shows](#shows)). Pins for non-speakers are ignored.

| Key | Scope | Edited | Feed tags | What it is |
|---|---|---|---|---|
| `show` | episode | `feed set` | none | Show link: a show's name creates it, an existing id/title links it. |
| `channel.title` | show | `feed set` (show) | `title` | Show name. |
| `channel.description` | show | `feed set` (show) | `description` | Show summary, plain text. |
| `channel.link` | show | `feed set` (show) | `link` | Show website (`https`). |
| `channel.language` | show | `feed set` (show) | `language` | Language tag (e.g., `en`, `pt-BR`). Defaults from transcript language. |
| `channel.author` | show | `feed set` (show) | `itunes:author` | Public show creator/author. |
| `channel.category` | show | `feed set` (show) | `itunes:category@text` | Apple Podcasts category (e.g., `Society & Culture`). |
| `channel.explicit` | show | `feed set` (show) | `itunes:explicit` | Explicit flag (`true`/`false`). |
| `channel.image` | show | `feed set` (show) | `itunes:image@href` | Square RGB artwork without transparency, 1400–3000 px: `https` URL, or local `.jpg`/`.png` copied beside audio on write. |
| `channel.owner.name` | show | `feed set` (show) | `itunes:owner/itunes:name` | Public owner name. |
| `channel.owner.email` | show | `feed set` (show) | `itunes:owner/itunes:email` | Public owner email (used by Spotify/YouTube verification). |
| `channel.copyright` | show | `feed set` (show) | `copyright` | Copyright line (without the word Copyright). |
| `channel.mediaUrl` | show | `feed set` (show) | none | Hosting URL template (`https`, ASCII, `<=2000` chars) with one `{file}` slot. |
| `channel.feedUrl` | show | `feed set` (show) | `atom:link@href` | Show feed URL; defaults to `{stem}.feed.xml` under `channel.mediaUrl`. |
| `channel.podcastGuid` | show | `feed set` (show) | `podcast:guid` | Permanent Podcasting 2.0 UUIDv5 derived from feed URL on first write. |
| `channel.season` | show | `feed set` (show) | none | Default season number for episodes (`1..999999`). |
| `channel.roster` | show | `channel.person[Name].role\|group\|img\|href` | none | Show host roster, matched to speakers by name (case-insensitive). |
| `item.title` | episode | `feed set` | `title` | Episode title. Defaults to project name. |
| `item.intro` | episode | `feed set` | none | One or two sentences leading the composed show notes. |
| `item.pubDate` | episode | `feed set` | `pubDate` | ISO 8601 date/time (defaults to first export). |
| `item.guid` | episode | made once | `guid` | Permanent `urn:uuid:...` (`isPermaLink="false"`), minted once on first feed write. |
| `item.enclosure.url` | episode | `feed set` | `enclosure@url` | Full `https` audio URL. Defaults to `channel.mediaUrl` + exported audio filename. |
| `item.enclosure.length` | episode | measured or made | `enclosure@length` | Exported audio size in bytes. |
| `item.enclosure.type` | episode | measured or made | `enclosure@type` | Exported audio MIME type (`audio/mpeg` or `audio/x-m4a`). |
| `item.duration` | episode | measured or made | `itunes:duration` | Rounded seconds from the exported WAV. |
| `item.explicit` | episode | `feed set` | `itunes:explicit` | Episode explicit flag. Inherits `channel.explicit`. |
| `item.season` | episode | `feed set` | `itunes:season` | Season number (`1..999999`). Inherits `channel.season`. |
| `item.episode` | episode | `feed set` | `itunes:episode` | Episode number (`1..999999`). Auto-assigned for `full` episodes on first write. |
| `item.episodeType` | episode | `feed set` | `itunes:episodeType` | `full` (default), `trailer`, or `bonus`. |
| `item.image` | episode | `feed set` | `itunes:image@href` | Episode artwork `https` URL. Inherits `channel.image`. |
| `item.audio` | episode | measured or made | none | Exported audio file (`mime`, `bytes`). |
| `item.chapters` | episode | Chapters list | `podcast:chapters` | Chapter markers (shown in notes and linked as `<stem>.chapters.json`). |
| `item.transcript` | episode | Transcript section | `podcast:transcript` | Exported non-empty VTT, SRT, and TXT transcripts. |
| `item.soundbite` | episode | Clips row | `podcast:soundbite` | Approved social clips (`startTime`, `duration`, optional title <=128 chars). |
| `item.person` | episode | Edit stage / `item.person[Name].*` | `podcast:person` | Credited speakers matched to `channel.roster`. |
| `item.notes` | episode | `feed set` | `description`, `content:encoded` | Full show-notes pin; unset composes intro, grounded bullets, chapters, credits, and transcript link. |
| `channel.locked` | show | `feed set` (show) | `podcast:locked` | `yes` or `no`. |
| `channel.type` | show | `feed set` (show) | `itunes:type` | `episodic` or `serial`. |
| `channel.block` | show | `feed set` (show) | `itunes:block` | `yes` (unset to remove). |
| `channel.complete` | show | `feed set` (show) | `itunes:complete` | `yes` (unset to remove). |
| `channel.newFeedUrl` | show | `feed set` (show) | `itunes:new-feed-url` | Moved feed `https` URL. |
| `channel.medium` | show | `feed set` (show) | `podcast:medium` | `podcast`, `music`, `video`, `film`, `audiobook`, `newsletter`, or `blog`. |
| `channel.updateFrequency` | show | `feed set` (show) | `podcast:updateFrequency` | Schedule text (<128 chars, e.g. `Weekly`). |
| `channel.trailer` | show | `feed set` (show) | `podcast:trailer` | `URL ISO-time Title`. |
| `channel.podroll` | show | `feed set` (show) | `podcast:podroll` | One `feed-guid [feed-url]` per line. |
| `channel.publisher` | show | `feed set` (show) | `podcast:publisher` | `feed-guid [feed-url]` (`medium="publisher"`). |
| `channel.funding` | show | `feed set` (show) | `podcast:funding` | `URL [message]` (default `"Support the show"`). |
| `channel.license` | show | `feed set` (show) | `podcast:license` | `name [URL]`. |
| `channel.location` | show | `feed set` (show) | `podcast:location` | Place name. |
| `channel.txt` | show | `feed set` (show) | `podcast:txt` | Short text note for apps/hosts. |
| `channel.socialInteract` | show | `feed set` (show) | `podcast:socialInteract` | `protocol URI [account-id]`. |
| `channel.chat` | show | `feed set` (show) | `podcast:chat` | `protocol server [space]`. |
| `channel.value` | show | `feed set` (show) | `podcast:value` | `hex-node-address [name]` (100% keysend split). |
| `item.funding` | episode | `feed set` | `podcast:funding` | `URL [message]`. |
| `item.license` | episode | `feed set` | `podcast:license` | `name [URL]`. |
| `item.location` | episode | `feed set` | `podcast:location` | Place name. |
| `item.txt` | episode | `feed set` | `podcast:txt` | Short text note for apps/hosts. |
| `item.socialInteract` | episode | `feed set` | `podcast:socialInteract` | `protocol URI [account-id]`. |
| `item.chat` | episode | `feed set` | `podcast:chat` | `protocol server [space]`. |
| `item.value` | episode | `feed set` | `podcast:value` | `hex-node-address [name]`. |
| `item.alternateEnclosure` | episode | `feed set` | `podcast:alternateEnclosure` | `URL [media-type]` (MIME inferred from extension when known). |
| `item.remoteItem` | episode | `feed set` | `podcast:remoteItem` | `feed-guid [item-guid]`. |

`item.pubDate` accepts any ISO 8601 date or time (bare time = UTC; offset converted to UTC; stored as `YYYY-MM-DDTHH:MM:SSZ`, or `YYYY-MM-DD` for a bare date so pages show that calendar day everywhere, rendered as RFC 2822 GMT). `item.season` and `item.episode` are integers `1..999999` (`bool` rejected).

Show-scoped rows save to the show file ([Shows](#shows)). `channel.mediaUrl` and `channel.person[Name]...` map to `ShowFile.media_url` and `ShowFile.roster` rather than `pins`; a hand-written `channel.mediaUrl` pin in the show file takes precedence over `media_url` when it is text. Optional rows are omitted until set ([Optional elements](#optional-elements)).

### Decision: The listing supports what the podcast feed standards support

<!-- decision
id: D-feed-full-standards
status: accepted
date: 2026-10-31
decided-by: calebn
evidence:
- #1777 owner, 2026-10-29: "basically anything that is supported, we should support"
- #2684 owner picks, 2026-10-31: agents draft episode text, not in-app AI
manual-review: Reviewers of feed changes check that a new field reaches Studio, CLI and MCP and adds no in-app AI
-->

The aim is to support everything RSS, iTunes and Podcasting 2.0 support, through the same fields in Studio, the CLI and MCP. Episode prose is drafted by agents, not by AI built into the app.

## Shows

Each show is a YAML file `PODCAST_CONFIG_DIR/shows/<id>.yaml` (default `~/.config/podcast_mcp/shows/`), managed atomically under a sibling `.<id>.lock` (`LOCK_WAIT_SEC = 15.0`, `feed_show_busy` on timeout) by `ShowStore` (`src/podcast_mcp/feed/show_store.py`):

- **`pins`**: `channel.*` values set by a person or guest (`channel.*` is refused for agents).
- **`roster`**: Host entries `{name, role, group, img, href}`. Episode credits come from distinct speakers on unmuted dialogue tracks (excluding `speaker_splits.crosstalk_lane` and tracks playing only saved segments), matched by case-insensitive name; unmatched speakers default to `guest` with a warning.
- **`media_url`**: Hosting URL template (`https`, ASCII, single `{file}`), initially unset.
- **`ledger`**: `{guid: episode_number}` assigned on first write.
- **`audio_files`**: `{guid: audio_filename}` for episodes using the show's hosting template (detects filename collisions).
- **`written_numbers`**: `{guid: {season, episode}}` recorded on each feed write (keeps `season` only when a numbered episode changes to `trailer`/`bonus`, reserving its `ledger` number).
- **`podcast_guid`**: Permanent Podcasting 2.0 UUIDv5 derived from `channel.feedUrl` (if set) or `{media_url}/feed.xml` on first write and kept even if the URL later changes; override via `channel.podcastGuid`.

Unknown top-level keys in `<id>.yaml` are preserved across writes (`extra="allow"`), while unknown keys inside `pins` or `roster` entries are dropped on write. Unreadable YAML files (I/O, UTF-8, schema, or `id` mismatch) raise `feed_show_unreadable` naming `<id>.yaml` and are never treated as absent: the episode lists the blocker, offers only other readable shows in the picker, and `feed set show` refuses creating a replacement until fixed or removed (`feed unset show` only unlinks the episode).

**Show selection (`EpisodeProject.feed.show_id`).**

| Readable shows on machine | Unlinked episode state |
|---|---|
| `1` | Implicitly `ready` with that show. |
| `0` | `none` (pending; `podcast feed set show "Name"` creates and links it). |
| `2+` | `choose` (pending with picker; `podcast feed set show <id-or-name>` links one). |

`show_id_for(name)` folds to ASCII `[a-z0-9-]` (`<=64` chars); non-ASCII or >64-char names append `-<8-hex sha256>` so distinct non-ASCII names do not collide. `feed set show NAME` matches existing `id`, case/NFKC-folded title, or spelled `id`; multiple matching titles without an `id` match fail with `feed_show_ambiguous`. Creating a new show is host-only (`actor_not_permitted` for agents). Linking/unlinking runs one `SetFeedShow` command (undo reverses the link, not show creation/edits).

**Editing shows.** `channel.*` edits write to the linked show under its lock (`feed_value_invalid` on bad input, `feed_show_missing` if unlinked, `feed_show_not_found` when `"link": true` names a missing id). `POST /api/feed/edit` accepts `by` (`person`, `agent`, `guest`, default `person`). `channel.person[Name].role|group|img|href` (or `channel.person[Name]` = role) creates/updates a host (default `role="host"`, `group="cast"`); unsetting without an attribute removes the host.

**Episode numbers.** On first write of a `full` episode, it takes a pinned `item.episode` if unused in that season, or else `max(season) + 1` (falling back to `max(show) + 1` for the first episode of a season; set `item.episode=1` on the first episode of a season to restart numbering at 1). `trailer` and `bonus` episodes get no automatic number. Written numbers persist across renames and season changes; duplicate `(season, episode)` across full episodes warns. Numbers live in the machine-local show ledger, not `episode.sharecut`.

## Writing the feed file

`podcast feed write -p P` (`feed_write`, `POST /api/feed/write`, `FeedService.write`) writes `export/<stem>.feed.xml` (channel + single item; `feed show --item` renders bare `<item>`).

- Refuses on any blocker (`feed_blocked`), minting no `guid` or episode number.
- First successful write mints `guid` (`urn:uuid:...`), `first_exported_at` (`YYYY-MM-DDTHH:MM:SSZ`, normalized on load, invalid rejected), explicit single-show `show_id`, and ledger number; History undo never clears `guid` or `first_exported_at`. Duplicating a project (`project/io.py`) strips `guid`, `first_exported_at`, `item.enclosure.url`, `item.pubDate`, and `item.episode` while keeping `show_id` and other pins.
- When `channel.image` is a local file, `<stem>.cover.jpg`/`.png` (extension from file header bytes) and `<stem>.feed.xml` publish atomically together (`render_atomic_all`), removing any stale cover of the other extension; both are included in Exported files / Download all.
- Idempotent: if `<stem>.feed.xml` and any cover copy already match, nothing is written (`file`: `none` | `current` | `stale`).
- **Agent policy**: `feed_write` / `WriteFeed` asks the host at either `agent_review` setting (`Effect.FEED` -> `pending_host_approval` in Review Queue) unless nothing would change (`written: []`) or a blocker stands (refuses immediately). Approval executes the current write with no History step, keeping the queue item on `feed_show_changed`, `feed_blocked`, or `feed_write_failed` (keeping any newly minted `guid`/number). CLI `podcast feed write` is refused for agents at either setting.
- **Export hook**: `export_episode_deliverables` (`export/episode.py`) calls `feed.writer.write_after_export` after audio/sidecars publish (skipped for agents with `FEED_NOT_WRITTEN` reminder); failures are logged and never fail export.
- **Audio tags** (`feed/audio_tags.py`): exported audio gets `title` (`item.title` pin or project name) and `album` (`channel.title` pin or project name).

## Optional elements

Optional Apple and Podcasting 2.0 rows accept one line of text validated by the same `shape` function that renders them (`extras.checked` in `feed/extras.py`), remain absent until pinned, and never warn when unset. Setting `channel.block`, `channel.complete`, or `channel.newFeedUrl` adds an `info` finding describing platform behavior. `podcast feed fields` lists all rows. Studio has no value-for-value UI beyond `channel.value` / `item.value`.

| Row | Written as | Feed element |
|---|---|---|
| `channel.locked` | `yes` or `no` | `podcast:locked` |
| `channel.type` | `episodic` or `serial` | `itunes:type` |
| `channel.block`, `channel.complete` | `yes` (unset to remove) | `itunes:block`, `itunes:complete` |
| `channel.newFeedUrl` | `https` address | `itunes:new-feed-url` |
| `channel.medium` | `podcast`, `music`, `video`, `film`, `audiobook`, `newsletter`, or `blog` | `podcast:medium` |
| `channel.updateFrequency` | text <128 chars (e.g. `Weekly`) | `podcast:updateFrequency` |
| `channel.trailer` | `URL ISO-time Title` | `podcast:trailer` |
| `channel.podroll` | `feed-guid [feed-url]` per line | `podcast:podroll` / `podcast:remoteItem` |
| `channel.publisher` | `feed-guid [feed-url]` (UUID) | `podcast:publisher` / `podcast:remoteItem medium="publisher"` |
| `channel.funding`, `item.funding` | `URL [message]` (default `"Support the show"`) | `podcast:funding` |
| `channel.license`, `item.license` | `name [URL]` | `podcast:license` |
| `channel.location`, `item.location` | place name | `podcast:location` |
| `channel.txt`, `item.txt` | short text note | `podcast:txt` |
| `channel.socialInteract`, `item.socialInteract` | `protocol URI [account-id]` | `podcast:socialInteract` |
| `channel.chat`, `item.chat` | `protocol server [space]` | `podcast:chat` |
| `channel.value`, `item.value` | `hex-node-address [name]` (100% keysend) | `podcast:value` / `podcast:valueRecipient` |
| `item.alternateEnclosure` | `URL [media-type]` | `podcast:alternateEnclosure` / `podcast:source` |
| `item.remoteItem` | `feed-guid [item-guid]` | `podcast:remoteItem` |

## Findings

Findings sort `blocker`, `warn`, `info` and carry `{key, severity, platform, message, fix, chapterAt?}`:

- **blocker**: Missing show (or unreadable linked show), missing `channel.title`/`channel.description`/`channel.link`, missing audio or WAV-only export, missing hosting/enclosure URL, blank/non-XML saved `item.guid` (preview omits damaged guid; write preserves project/ledger/prior XML), or refused/wrong-type stored pin/credential URL (`item.title` has `needs=None` when blank/pending, and blocks only on a refused/wrong-type pin). Never stops audio export.
- **warn**: Missing `item.intro`, `channel.language`, `channel.category`, `channel.explicit`, or `channel.image`; local artwork unreadable, non-square, outside 1400–3000 px, CMYK, or transparent (Apple); `channel.description` >4,000 bytes (Apple); `notesHtml` >10,000 chars (Apple) or >4,000 bytes (PSP-1); soundbite outside 15–120 s (Podcasting 2.0); speaker defaulted to `guest` (Podcasting 2.0); exported audio duration >1 s off from edited episode; missing/stale `.chapters.json` (keyed `item.duration`); untitled chapters (carries raw `chapterAt` seconds only when a single chapter has that exact unique start time), chapters sharing a printed second, or chapters at/past episode end; duplicate audio filename across show episodes; duplicate `(season, episode)` among full episodes; unreadable unlinked show files, ignored ledger entries, or unreachable refused roster entries.
- **info**: `item.guid` unminted (`Created when you write the feed file.`), missing `channel.author` (Apple) or `channel.owner.email` (Spotify/YouTube), unnumbered episode (Apple), `item.title` >100 chars (Spotify), chapter title >=45 chars (Apple), drifted pins, and `channel.block`/`channel.complete`/`channel.newFeedUrl` advice.

## Hosting

`channel.mediaUrl` (`https`, ASCII, `<=2000` chars, single `{file}`, no `user:pass@` authority credentials) generates URLs for audio, `.chapters.json`, transcripts, copied artwork, and `<stem>.feed.xml`. `item.enclosure.url` overrides the audio URL. Missing hosting shows `"Where will this be hosted?"` and omits the XML element (never emits a placeholder). URLs containing authority credentials are hidden in the view and block `feed write`.

In `export/` (by sanitized project stem): `<stem>.mp3` or `.m4a` provides enclosure size/type (preferring `export_render.json` match, else MP3); `<stem>.wav` provides duration unless the export that wrote the enclosure left the WAV unwritten in `export_render.json`; `<stem>.chapters.json` is linked when chapters, hosting, and audio exist (missing/stale warns on `item.duration`); `<stem>.feed.xml` is `stale` if non-UTF-8. Reusing an enclosure filename of another episode in the same show (case-insensitive) warns on `item.enclosure.url`.

### Decision: RSS links captions and plain text while Markdown stays a separate export

<!-- decision
id: D-rss-transcript-formats
status: accepted
date: 2026-12-03
decided-by: calebn
evidence:
- #2684 beta scope and closure, verified by #5238, #5239, #5241 and #5242.
enforced-by:
- tests/test_feed_adapters.py::test_exported_txt_is_added_to_all_feed_previews_and_the_saved_feed
- tests/test_feed_service.py::test_read_only_links_the_nonempty_canonical_txt_export
-->

Export Markdown from Transcript to edit a copy in another app such as Google Docs.
The feed omits Markdown. Changes to that copy never update the episode transcript.

The feed links to each existing `<name>.vtt`, `<name>.srt`, and `<name>.txt` that is not empty, in that order. The TXT entry uses `text/plain`. The generated show notes link to the first available transcript in the same order.

An exported transcript remains linked when its recorded language is blank or contains text XML cannot carry. Its link has no language attribute in that case. The show's language can still be set independently. Valid language tags keep their recorded spelling.

## Feed XML

`podcast feed show --xml` emits UTF-8 RSS 2.0 (`itunes`, `podcast`, `atom`, `content` namespaces) with unknown elements omitted; `--item` emits the bare `<item>`. `description` and `content:encoded` wrap sanitized notes in CDATA (`p`, `ol`, `ul`, `li`, `a` only; pinned `item.notes` becomes one `<p>` per non-blank line because apps reject `<br>`). Podcast Taxonomy roles serialize lowercase (`co-host`). A show file failing UTF-8 decode (`feed_show_unreadable`) blocks publication if linked and warns otherwise.

## Guests

- **Access**: Shares with `CAP_VIEW` read `GET /api/review/{token}/feed` (rate-limited, returning `{view, itemXml}`). Only an Editor share link can edit (`POST /api/review/{token}/feed/edit`, `POST /api/review/{token}/feed/write`, or `SetFeedField`/`ClearFeedField` via `POST /api/review/{token}/daw/document/command`); Viewer/Commenter shares receive `share_capability_required`. Guest MCP exposes no dedicated feed tools: an Editor agent writes via `guest_submit_document_command` (`SetFeedField`/`ClearFeedField`) and reads via the HTTP route.
- **Gates**: `/api/review/{token}/feed/edit` runs `require_guest_show_edit` + `guest_pinnable`: unknown keys return `feed_field_unknown`, episode/non-pin rows return `feed_field_not_editable` / `feed_field_edit_at_source`, and `show`, `host_only` show rows (`channel.mediaUrl`, `channel.feedUrl`, `channel.podcastGuid`), and local artwork paths return `share_capability_required` (blank artwork is an unset). Document command `authorize_document_payload` permits only `guest_pinnable(..., "episode")` (`feed_field_unknown` or `share_capability_required`) and refuses `by="agent"`.
- **Attribution, conflict checks, and redaction**: Server stamps guest pins `by="guest"` (`Guest` badge in Deliver; host re-edit sets `by="person"`), undoes as one step (`UndoHistory`), and enforces `expected` baseline checks on `item.*` (`409 feed_field_changed`; `channel.*` takes no `expected`). Guest responses strip unlinked show choices (`choose.shows = []`), strip host directory prefixes from local art values, omit host paths from `feed_value_invalid` and `feed_write_failed` (`500`) errors, and sanitize WebSocket/document events to command `type` only.

## Surfaces

| Surface | Read | Edit |
|---|---|---|
| CLI | `podcast feed show -p P [--json \| --xml \| --item \| --notes \| --shows] [--check [--strict]]`, `podcast feed fields [--json]`, `podcast feed copy list\|check -p P` | `podcast feed set -p P KEY VALUE\|@FILE`, `podcast feed unset -p P KEY`, `podcast feed write -p P`, `podcast feed copy propose\|accept\|reject -p P` |
| MCP | `feed_read(project_path, view)` (`facts`, `item_xml`, `feed_xml`, `notes_html`, `show`), `list_grounded_copy_tool(project_path, status, detect_callouts)` | `feed_set(project_path, field, value)`, `feed_unset(project_path, field)`, `feed_write(project_path)`, `propose_grounded_copy_tool(...)`, `decide_grounded_copy_tool(...)` (host only) |
| HTTP | `GET /api/feed?path=`, `GET /api/review/{token}/feed`, `GET /api/feed/grounded-copy` | `POST /api/feed/edit` (`{path, edit, by?, expected?}`), `POST /api/feed/write` (`{path}` -> `400 feed_blocked` / `500 feed_write_failed`), `POST /api/review/{token}/feed/edit\|write`, `POST /api/feed/grounded-copy/decide\|check` |

- **CLI / MCP behavior**: `--check` exits `1` on blockers (`--strict` also fails on warnings and drifted pins); `--xml` prints XML then warns on stderr and exits `1` while blockers stand (`--item` always exits `0`). Unreadable `@file` raises `feed_file_unreadable`; unknown MCP `view` raises `feed_view_unknown`; `feed_set` coerces numbers and booleans to text (`2` == `"2"`). Chapter findings print a repair hint naming `podcast edit list-chapters` and `podcast edit update-chapter` (use `--title '' --at-time <sec>` for untitled chapters).
- **Agent boundaries**: MCP `feed_set`/`feed_unset` refuse `channel.*`, link existing shows via `show`, and pin `item.*` (held unless agent review is off). CLI `podcast feed set`/`unset` refuse `channel.*` at either agent review setting; `podcast feed write` is refused for agents at either setting. `propose_grounded_copy_tool` / `podcast feed copy propose` are not held (`replace_pending` only drops agent-authored pending proposals); `decide_grounded_copy_tool` / `copy accept|reject` are host-only.
- **Stored invalid-value rules**: Refused stored pins (`http://`, >2,000 chars, invalid date/artwork/person attrs) block `feed write`, except a missing local `channel.image` file (reported as missing; missing/non-https `item.image` blocks). A valid `channel.mediaUrl` pin overrides stored `media_url`, while a refused or wrong-type pin never falls back to `media_url`; `feed set`/`unset channel.mediaUrl` updates/clears both. Excluded/muted speakers raise no finding for refused attrs; blank roster names are ignored; unreachable roster names (`]`, >128 chars, leading/trailing spaces, non-XML/surrogate chars, or case-insensitive duplicates) emit one unnamed warning instead of a blocker.
- **Capabilities, skills, and progress**: Capabilities `daw.feed.read`, `daw.feed.edit`, `daw.feed.write`, `daw.feed.groundedCopy`; skills `podcast-rss-feed`, `podcast-show-notes`. Progress tasks report phases `read`, `edit`, `check`, `write`, `fields` (`contracts/progress-richness.json`).
- **Grounded copy**: `propose_grounded_copy_tool` / `podcast feed copy propose` check bullets and clip copy against the audible transcript. Accepted bullets render under **Highlights** and **Links mentioned** in `notes_html` (after `item.intro`, before Chapters) without overwriting pinned `item.notes` or `item.intro`. Each bullet tracks a 45-second source audio passage across cuts, moves, and copies (`feed/grounded_copy_places.py`; legacy bullets without a passage or replaced track recordings keep their time), re-checking via `feed/grounded_copy_check.py`: unsupported or ungrounded-accepted text shows `grounded: false` under **Accepted, but not in the transcript** with **Remove from notes**; deleted passages leave the notes as **Passage cut** (restorable via undo).

## Where it lives

| Piece | Path |
|---|---|
| Registry, optional elements, resolver, XML, notes, artwork, URLs, tags | `src/podcast_mcp/feed/` (`fields.py`, `field_resolvers.py`, `optional_fields.py`, `extras.py`, `resolve.py`, `render.py`, `notes.py`, `artwork.py`, `urls.py`, `chapter_checks.py`, `audio_tags.py`, `model.py`, `grounded_copy*.py`) |
| Show files and lock | `src/podcast_mcp/feed/show_store.py` ([persistence](persistence.md)) |
| Inputs and atomic feed writer | `src/podcast_mcp/feed/inputs.py`, `src/podcast_mcp/feed/writer.py` |
| Persisted shape | `src/podcast_mcp/models/feed.py`, `EpisodeProject.feed` ([episode format](episode-format-v2.md#feed)) |
| Service & CLI orchestration | `src/podcast_mcp/services/document/feed.py`, `feed_cli.py`, `grounded_copy.py` |
| Document commands | `SetFeedField`, `ClearFeedField`, `SetFeedShow`, `WriteFeed` ([session sync](session-sync.md#document-plane-api)) |
| Adapters | `src/podcast_mcp/cli/feed.py`, `src/podcast_mcp/mcp/tools/feed.py`, `src/podcast_mcp/gui/routes/feed_routes.py`, `src/podcast_mcp/gui/routes/review_share.py`, `gui/web/src/types/feedView.ts` |
| Export hook | `src/podcast_mcp/export/episode.py` (`feed.writer.write_after_export`) |

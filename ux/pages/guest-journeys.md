# Guest journeys — review link flows

Plain-language steps for `/r/{token}`. Public review link URLs are
`https://sharecut.studio/r/{token}`. No project JSON. Pair with
[Screens → Guest / share](#/screens/guest-share).

Guest clip lists recognize clips from the same recording without exposing recording
filenames or host paths. Their opaque identities remain stable across sessions on
the same host installation. A guessed path cannot reproduce an identity without
the host's private secret.

---

## 1. Cold open → listen → comment (Commenter)

**Setup:** A Commenter link, the default role. Every review role opens ShareCut Studio; there is no separate listen page. Guest opens the link on a phone or a laptop.

```mermaid
flowchart TD
  open[Open review link] --> daw[ShareCut Studio guest + Role chip]
  daw --> play[Play the review mix]
  play --> scrub[Scrub to a moment]
  scrub --> note[Tap Comment, type, post]
  note --> done[Host sees comment in ShareCut Studio]
```

1. Guest lands in ShareCut Studio with a **Commenter** Role chip in the header (accessible name "Commenter: can comment"; the first visit also shows a one-time hint). The header names the version heard (for example "Rough cut") with a live glyph when the link follows the latest version, or a pin when it is pinned (frozen on that version; an unpinned link is live). If the host publishes a newer cut, a following link shows a pill "New version: Intro fix · Listen" for 10 seconds, then keeps a small dot on the version line until the guest listens; **Listen** reloads onto the new version. A pinned link shows its published version while that version is available. The page checks on load, every 30 seconds and when the tab returns.
2. The link opens on the guest **Review** layout. On a tablet or desktop the center column is the one expanded Player (a card with the episode overview, drawn as the waveform of the mix the guest hears (a flat line only while it loads or when the waveform is unavailable: the host has no local copy of that mix, the mix is silent, or it could not be decoded), the time and the total duration, Play and ±15 s; the waveform is the review audio's own length, and a pinned Viewer or Commenter link reads its clock, Script and duration from the published timeline, so the two match and later host edits do not move them (unpinned and Editor links use the live timeline); it shows Mix out of date, with no Refresh mix (an Editor on a share link gets Refresh mix), only when the server says the mix the guest hears is behind the host's edits (never on a pinned Viewer or Commenter link, whose mix is the published one) (transcript and unmixed-stem state never trigger it), and shows No mix yet only when Play finds no mix to play; clicking or dragging the overview moves the playhead there, Esc during a drag puts it back, and the arrow keys step 1 s, Shift with an arrow steps 5 s, and Page Up and Page Down step 10 s; the bottom Player bar is not mounted there unless the window is very short (30rem tall or less, or a visual viewport of 480 px or less, which an on-screen keyboard causes; once that short, it stays so until the visual viewport is 520 px tall), where the bar replaces the card), then, for a Commenter or Editor, the comment field, then the read-only transcript; the left column is the queue (a Viewer's lists comments only, a Commenter's is reduced to **Comments** and **Your suggestions**, and an Editor's also holds the suggested cuts with **Cut** and **Keep**). Selecting words in the transcript floats a bar with **Comment** and **Suggest a cut** (an Editor link reads **Cut**; a Viewer link gets no bar; a pinned Commenter link, which plays a published copy, gets **Comment** alone, because the server refuses every suggestion there; an unpinned Commenter link gets both). On a phone (a Viewer or Commenter link) the layout is **Listen**: the transcript (or, when the link has none, the chapter list or a cover) fills the middle, one comments row (only while the link holds comments, suggestions or something needing attention) sits above the Listen dock, and the dock holds the always-visible overview strip, the time and total duration, Chapters (only when the link has chapters and they do not already fill the middle), Back 15, Play, Forward 15 and, on a Commenter link, a **Comment** button (its label shows when the dock is wider than 23.5 rem and the frame is not folded, an icon alone otherwise; a Viewer link has no Comment button and never gets a text field; a folded frame, such as a short landscape phone, cuts the dock to one row: Back 15, Forward 15, the total, the chapter name and the Comment label give way); on a Commenter link no text field is on screen until the guest taps Comment, and the queue lives in a Comments sheet opened from the row. While the link loads, the guest sees a grey skeleton of this layout after 300 ms, and "Still loading…" with Retry at 4 s; a press on Retry reads "Trying…" for 4 seconds. A transcript that fails to load shows its own Try again in the transcript region while the rest keeps working (the queue and the Player, and the comment field for a Commenter or Editor; on a phone Viewer or Commenter link, the comments row, the dock and, on a Commenter link, its Comment button). Nothing else is open; the Inspector stays closed until the guest selects something. Until the project has loaded, the dock's **Comment** button is off, so a tap cannot be lost.
   - On a tablet or desktop the card opens on the first undecided item in the guest's queue, and moves to an earlier one that arrives late until the guest's first tap, click, scroll, key press with focus inside the Review stage, focus in the stage, or mouse movement over the card. A guest's card A/B stays local to the card, and switching A/B announces the active side politely. The phone Listen layout has no card.
   - If the queue arrives before the Script words, only the Script region shows the loading skeleton. It follows the same 300 ms delay and offers **Retry** after 4 seconds. If the words fail to load, **Try again** stays in that region while the rest of the page remains usable (the queue, the Player and, for a Commenter or Editor, the comment field; on a phone Viewer or Commenter link, the comments row, the dock and, on a Commenter link, its Comment button). The empty-transcript message appears only after loading finishes with no readable transcript. A View-only link loads the Script the same way. After that first load, when the host edits and the words of some lines are fetched again, the Script does not go back to the skeleton, even if every line is affected: it stays on screen, and the lines that are not known yet (the host cut or corrected them, or changed their timing so their shape differs) show grey bars in place of their words, set in the text's own lines, with "Updating this line" for a screen reader, while the Script is marked busy. A line the guest already read keeps its words (without their times) meanwhile, including a line that only moved later or earlier: tapping one does not seek, and it is not highlighted as it plays; the tap, or a selection gesture on it, says "Refreshing the transcript. Try again in a moment." When a cut above the reader changes where a line starts, the Script keeps their place at the surviving word. A following guest's Script does not scroll through any number of refreshes until the words are back. A Commenter's or Editor's selection stays on its words when they switch between phone and wide layouts and the host edits afterward. While their lines are held or bars, the selection stays as it is and nothing is announced, including when a selection across speakers temporarily has no timing; once the words are live it moves with the same words (found by their place in the recording, so also into the second half of a line a cut split, and never to an equal-text neighbour) if a cut renumbered them, even one that took only struck words; it is cleared if a selected word is gone (cut, its text corrected or its timing changed), if it cannot be told which of two placements of the same recording was picked, or if the refresh ends in the Try again cover. While the words are missing **Comment** and **Cut** are off with the same reason, **C** says it instead of commenting at the playhead, and **Post** refuses with it; text typed meanwhile is kept, and the next keystroke, or Post once the words are back, pins it to what is selected then. If a refresh does not move for 35 seconds the Script gives way to the Try again cover, as for a failed first load, everywhere on the page that reads the transcript at once; Try again asks the document recovery again (joining one still running) and then the words, and the 35 seconds start over. Anything that changes the episode's version in the meantime starts the 35 seconds over, so the cover can arrive later than that: about a minute after the edit in one measured run (#3909). A host whose edits keep arriving faster than the words can land restarts the 35 seconds each time, so the held lines stay read-only for as long as that goes on. A failed refresh shows the same cover. If focus has fallen back to the page, it moves to **Try again** so Enter can retry the transcript. A field or control that still has focus keeps it. All of this holds for a phone and a tablet or desktop alike, for a Viewer, a Commenter and an Editor: a Viewer link has no selection, **Comment** or **Cut**, so only those sentences are void for it; the bars, the held words, the reading place and the 35 seconds apply to it too. A host sees its Script as before, except that a transcript range it selected inside its own word-free window is refused with the same reason when it comments on it or cuts it. Two other things a host sees differ: a word-detail reply that lands while the document is recovering waits for the recovery instead of showing the failure cover, and for a host there is no 35-second limit on that wait; and the comment composer's chip keeps the one it last showed while the words of a selected range are refreshing.
   - Chapter positions and seeks use the episode end shown by the Player clock. A chapter beyond that point displays and seeks at the end. Chapters at the same position share one overview tick.
   - If a change to the episode audio pauses playback, Studio says why. The guest resumes with Play. On an unpinned live review link, in-place audible updates crossfade cleanly and show a non-blocking **Episode updated.** notice without forcing a refresh, edits spanning the playhead jump to the next surviving audio (and truncations past the end settle at the new end without looping), and the Player shows a live sync pill (**Synced**, **Updating…**, or **Offline — playing last version** when the host or connection drops while keeping the loaded snapshot and playable audio intact until reconnect). Pinned links never show live sync or live-edit notices.
   - If shared audio is damaged on an Editor link or an unpinned Viewer or Commenter link and the browser has no fresh saved manifest, Studio says **Shared audio unavailable. Ask the host to check the link.** Use **Retry** after the host checks. Pinned Viewer and Commenter links play the published mix when the published timeline is available.
   - After starting the episode on a phone, the listener can use the device’s media controls to pause, resume, or skip.
   - Above the comments sits a **Script** of the words heard in the mix (nothing the host cut or ignored): a live Commenter link's Script labels itself *You can comment and suggest edits* on a tablet or desktop (on a phone it has no label) and an Editor link's has no label; it highlights and follows the word being played, and clicking a word moves the playhead there. A Commenter or Editor can drag across words to select a range. A live Commenter can suggest a cut or mute for the host to review. An Editor can cut or mute directly. On a published copy a Commenter can select words and comment, and the desktop or tablet Script label reads *Published copy · you can comment*. For roles that can select, a double-click, a double-tap or a long press selects the word (a click or tap only moves the playhead there), and Esc or **Clear selection** in the Script header clears the selection. Scrolling it by hand stops the following and shows **Back to playhead**, which scrolls the playing word to the middle and follows again. When the Script returns after a short viewport or a change between phone and desktop layouts, it keeps the paused reading place. It also keeps that place when text wraps or fonts settle. A later manual scroll takes precedence over earlier keyboard focus. Wheel or touch input that does not move the text does not pause following. While paused, resizing keeps the focused word and its focus ring visible. Returning the Script does not take focus or scroll away from a focused control outside it. Opening another episode starts following again. On a phone, a Viewer or Commenter link's Script fills the middle between the header and whatever sits above the dock (the comments row, or the composer while the guest writes) and a Viewer link's carries no header row, only one *Read only* caption line, while a Commenter link's carries a one-row header holding the Follow pin and, while words are selected, **Clear selection**, with no label because the Role chip says it, so no line moves when a selection starts or clears; it scrolls inside, and a short landscape phone folds the dock to one row so the words keep their room. On a phone an Editor link's Script is kept short (about a sixth of the screen height) so the comment field and its send arrow stay in view on first load, even at 320x568; it keeps its header row and scrolls inside. On a very short window (30rem tall or less, or a visual viewport of 480 px or less, which an on-screen keyboard causes; once that short, it stays so until the visual viewport is 520 px tall), the Script is hidden for a guest on a tablet or desktop and for a phone Editor, so the composer keeps the room; a phone Viewer or Commenter keeps it at any height. A Viewer link's Script labels itself *Read only*, follows playback, and a click or Enter on a word moves the playhead there; it has no drag selection, grips or selection bar. A View-only link's Review queue shows the comments only: resolved ones sit under Decided, and nothing in it decides (no Cut, Keep, Find more or Deliver). For a guest who cannot decide, a queue holding one kind of item, or none, has no Filter, no Sort menu (⋯) and no group heading, and lists by time; that is every View-only queue, and a Commenter's until it also holds the guest's own suggestions. The host and an Editor link keep Filter and Sort whatever the queue holds. Its count line ("2 comments") is read by a screen reader only until the host has resolved a comment, then shows "1 of 2 resolved". A Commenter's queue of comments plus the guest's own suggestions shows that line, a Filter with All, Suggestions and Comments, Sort and group headings.
3. Guest plays and scrubs, types a note and posts it: on a tablet or desktop Commenter or Editor link tap the field, type, press Enter (desktop) or tap the arrow inside the field; on a phone Editor link the field is docked at the foot (inline in the card when the layout is 30rem tall or less; the keyboard does not count), so type and tap the arrow; on a phone Commenter link tap **Comment** in the dock, which pins the time, pauses a playing episode and opens the composer with a Close button, then type and tap the arrow (**Post** or **Close** plays on again if Comment paused it and nothing touched the transport since, and focus returns to Comment), with no mode, menu or ruler first. On a phone Commenter link, after a post the comments row reads "Comment added at 1:26" for about 3 seconds; after that the row shows the comment sitting in the 15 seconds before the playhead, if there is one, else the count. A tap on the row opens the Comments list: with a comment being heard it is scrolled to that comment and highlights it, with none it opens on the comment last selected, or at the top (a row in the list plays the comment and opens its thread). A **Your name** field sits above the comment field (Enter in it moves to the comment; on a phone Commenter link it appears with the composer, never before the guest taps Comment, and on a phone Editor link it is always there) until this browser knows the name; after the first post the composer says "Posting as <name>" with a **Change name** button that brings the field back, and a blank name posts as Guest. The host sees the name on the comment. The time chip that leads the field shows where the note lands. On a tablet or desktop Commenter or Editor link, and on a phone Editor link, it follows the playhead until the first keystroke, then pins to where the playhead was at the first character; if the guest clears the field it follows the playhead again, and undo after clearing pins again at the time first typed. On a phone Commenter link the dock's Comment pins it at the time of the tap and it never follows the playhead; text kept by Close keeps its time when Comment is tapped again, and with nothing typed Comment pins the playhead as it is at that tap. While the field is empty the arrow is off and a note under the field says why ("Write a comment to post."). A time set by **C**, Comment here or a selected range stays. A range selected on the timeline, or a time set by **C** or the Player's Comment button (the dock's, on a phone Commenter link), arrives as a pinned chip; the ruler only seeks. After Post a toast confirms it on every screen size. On a tablet or desktop Commenter or Editor link, and on a phone Editor link, the field clears and stays on screen but is not focused (focus rests on the Review stage itself), so the next note starts with a tap in the field and a phone's soft keyboard closes. On a phone Commenter link the field closes instead and focus returns to Comment. A failed post keeps the text and shows the reason under the field. No Inspector opens on any screen size; the comment appears in the queue. Replies and action-item check-offs work on the same thread. Clicking a comment row in the queue, or pressing Enter on it, selects it and plays that comment's clip with 2 seconds of lead and tail (so does its thread card); stepping the queue with the arrow keys only selects; Pause, or any seek (overview, Script word, chapter, skip), stops the auto-stop so the guest is never forced to hear the whole clip. A Viewer link shows the comments with no field and no reply. On a phone the guest can lock the screen and keep listening: the lock screen or notification shows the episode title, the real duration and a moving position, and sends Play, Pause, back and forward 15 s and scrubbing to the page; opening the link does not take over the lock screen until Play. Scrubbing to the end leaves the position there as the episode pauses. Press Play to start from the beginning. While a source preview plays, episode progress is blank. After the preview finishes, the paused position is where Play resumes the episode.
4. After the host resolves feedback in ShareCut Studio, the guest sees its resolved state. The host can reopen a thread. Anonymous guests cannot resolve threads from the review link.
5. If the host laptop sleeps or the tunnel drops before the page opens, the guest sees the cover "The host's computer is asleep" with **Try now** (not a broken blank app); it tries again every 30 seconds, and a press on **Try now** reads "Trying…" and then says "Still asleep." if the host is still away. If the guest's own device has no connection the cover reads "You're offline" instead, the page opens the episode by itself when the connection is back and the host answers (if the host is away the cover becomes the asleep one), and **Try now** answers "Still offline." if it is not.

A Viewer (listen-only) link shows no comment field and no Comment button.

On a link that cannot edit, the clip inspector says so in text ("This link can view, but not edit, clips. Ask the host for an editor link.") and a track the host muted shows "Muted in the mix. Only the host and editors can unmute it." beside its Mute button.

A revoked or unknown link shows "This link doesn't open anything. Ask the person who sent it for a new link." A share built without `view` (API only, no role mints one) opens the same cover. A link that fails for another reason (a busy host, a busy link, a refused sign-in, a network that does not pass the page through, a server error) shows "This link did not load" with one plain sentence for that reason and, where pressing can help, **Retry**; the cover never shows the server's own text, and neither does the cover the studio shows in its own transcript region when its first read of the episode fails after it has opened, which reads the same words for the same cause (a link the host turns off after the studio has opened ends on this same cover, and anything the guest had typed and not sent is handed back under it with a button to copy it). [Guest share screen](#/screens/guest-share) lists each case.

The comment fields fit narrow phones without horizontal page scrolling.

**Success:** First useful comment in under five minutes without explaining "ShareCut Studio."

---

## 2. Suggest a cut (Commenter)

Live Commenters and Editors select words in the Script, for example a stray
"Um." Editors can also select a timeline passage. Choose the intended occurrence
when it repeats. A live Commenter sees **Play full mix, Suggest cut,
Suggest mute, Comment**; the suggestion leaves clips unchanged until the
host or an Editor selects the pending edit and approves it. On a pinned Viewer or Commenter link this is refused with `frozen_review_view` (see docs/gui-viewer.md, Frozen review view), so a frozen Commenter is not offered Suggest cut, Suggest mute or a retime of its own suggestion, and a refusal that still arrives is answered inline rather than filed under Needs attention (a refused offline replay is still filed); Editors, the host, play-only links and unpinned review links keep their live behavior. An Editor sees **Cut** and
**Mute** instead, and they apply at once, exactly as for the host. Either way one
History Undo restores the whole action. Disabled actions explain permissions;
Export is host-only. Changed selected audio requires reselection.

On a lane with multiple takes, transcript selection starts from the take shown.
Two takes can both have word zero. A session-scoped cut can still ripple across
matching timeline clips under the existing session policy.

On a phone, Editors can open Timeline and arm **Select range** in the Edit
corner for a touch drag. They can also use numeric In/Out and lanes at the top
of the selection sheet, with **Cancel range selection** in the same sheet.
Viewers can play and seek in the mix. The Viewer link has no timeline range or
transcript selection. Where range playback is available, stale audio asks for
host Refresh. Guests receive no isolated selected-track audio through this
action.


**Setup:** A live Commenter link. Commenters on a pinned link can select words and comment, but cannot propose, retime or audition pending edits.

```mermaid
flowchart TD
  open[Open review link] --> daw[ShareCut Studio guest + Role chip]
  daw --> listen[Review queue]
  listen --> select[Select a region / pending]
  select --> propose[Propose cut - not hard apply]
  propose --> host[Host or Editor reviews pending suggestion]
```

1. The header Role chip reads *Commenter*.
2. Guest can propose structural cuts; they become **pending**, not committed.
3. A Commenter retimes only its own suggestions: the drag handles and timing fields appear only on those, and the server refuses another guest's. Other guests' suggestions and host pending edits show their timing read-only; a guest never sees an agent's held edits. A pending edit can also carry one plain "why" sentence such as *A 2.9 s gap* or *Jon cuts off a word and says it again*. Otherwise, the card leaves the line out. For a guest's ordinary source proposal, the card shows Start and End fields; each commit snaps those source bounds to silence. Exact range proposals keep their sealed timeline footprint and have no source timing controls.
4. With `play`, press **Hear before** or **Hear after** on the Action bar (a Viewer link has a single **Hear**) to hear an exact range proposal in the full mix before the host or an Editor decides. The preview does not change the project.
5. On a live or pinned Commenter or Editor review link (excluding Deliver Listen), the Review bar offers 1-tap **Approve episode** for the current audio state (**Withdraw** clears it). On a live link, if the episode's heard audio changes afterward, the status updates live to **Changed since approved** with **Re-approve episode** and concise source-term change bands (project copies/moves, comments, show notes, chapters, and track label renames leave approval intact; Undo restores **Approved**). On a pinned link, approval stays bound to that published version independently of live draft edits. Viewer links read status only.
6. Only an Editor or the host approves or rejects a proposal, exact range proposals included. A Commenter's Approve and Reject controls on an exact range proposal explain this and stay disabled.

---

## 3. Editor approves on phone

**Setup:** An Editor link.

This journey covers every pending proposal, exact selected-range proposals
included. A completed **Approve**, **Reject**, **Cut** or **Keep**
from the Action bar or the Inspector, offers **Undo** in the feedback toast when an edit changed, including
trusted interactive approval. A reply that changed no edits says
so without Undo. History remains the backstop.

```mermaid
flowchart TD
  open[Open share] --> banner[Editor Role chip in the header]
  banner --> chip[Tap the Review tab, badged with the pending count]
  chip --> tl[Review queue, suggested cuts]
  tl --> audition[Hear rendered before or after]
  audition --> decide{Cut / Keep / Ask}
  decide -->|Ask| thread[Inspector Ask thread]
  decide -->|Cut, Keep, Approve or Reject| done[Decision applied]
```

1. **An Editor gets the suggested cuts in the Review queue** with **Cut** and **Keep** (the Review stage badge counts them); Find more, unsure-word Fix, Looks right and Resolve stay with the host, a cut over an unsure word is held with no Cut ("The host checks the unsure word first."), and while the transcript is unchecked the server refuses an Editor's Cut, which shows under Needs attention until the host checks or waives it. When an approved cut drops or collapses existing chapters, the Undo toast names the removed chapters. A Viewer queue is comments only, and a Commenter's also lists the guest's own suggestions. The same decision is on the Timeline overlay and the inspector (Cut or Keep; Approve or Reject for a split, an exact range or a suggestion with no accept action).
   An Editor link also opens **Deliver** (spec: the same list of outputs without Listen link and Clips; Chapters are editable, and Export shows only when the host allows share-link exports; today the page shows the four checks, Files and the **Podcast listing**). It has no bounce or sharing. After an edit or Undo, the Player cut indicator ("−3.2 s", "−12 s", "−1 min 12 s", hidden when nothing is cut) and Review's "saves" totals update from the same saved cut total as the host and read by the same rule. An Editor's Deliver shows four checks (Suggestions, Comments, Unsure words, Mix up to date) and no **Edits saved** row. The Editor edits the episode's values (title, intro, notes, the episode's own hosting address) and the show's plain values (name, description, author, category), and writes the feed file; each value an Editor sets carries a quiet **Guest** mark. The show itself, the show's hosting address template and local artwork stay with the host ("Only the host can change this."), and artwork and hosting addresses must be https addresses (a bad one is refused in plain words before it is sent). A note at the top reads "You can edit this listing. The show and the hosting template stay with the host." A Commenter or Viewer link has no Deliver stage.
2. The Review tab in the phone's bottom Stage bar carries the count of cuts waiting for review plus open comments (a cut over an unsure word is the host's and is not counted for an Editor) and opens the Review queue (an Editor link has no Listen layout).
3. Listen-first: hear after (Suggested; skip the pending band) or before from the Action bar, then Cut or Keep (Approve or Reject on the Action bar for a split, an exact range or a suggestion with no accept action); Inspect opens the sheet with the timing fields. Ask lives in the pending inspector thread.
4. An Editor also edits the episode by hand: **Cut** and **Mute** on a selected word or range, **Fix text** and **Find and replace**, and **Keep** on the seam of an approved cut. Each applies on the host's episode, the toast offers Undo for the Editor's own step, and a hold from the server is told in one plain sentence, not as a Needs attention conflict. On a phone the Editor's header keeps the episode name, Role, Undo and Redo, with people, search and appearance behind **More** (a folded frame, such as a short landscape phone, shows them in the Stage menu instead), so the name keeps at least 107 px even at 320 px wide or with large text. At 20 rem and under **Redo** leaves the bar: it stays in More (or the Stage menu when folded), with the reason when it is off, in Commands and shortcuts and in History.

---

## 4. Offline edits → Needs attention

**Setup:** ShareCut Studio guest (`view`) loses network while editing; reconnects later.

```mermaid
flowchart TD
  edit[Guest edits offline] --> queue[Edits wait locally]
  queue --> back[Network returns]
  back --> drain[Queue drains]
  drain --> ok{Host accepts?}
  ok -->|yes| synced[Timeline updates]
  ok -->|conflict| attn[Needs attention rows in the Review queue]
  attn --> dismiss[Dismiss or resolve with host]
```

1. Offline edits queue silently.
2. Structural ops may demote to **propose** when policy requires.
3. Conflicts surface as **Needs attention** (dismissible list, capped at 5 items
   with a trailing "+N more" once more are queued) — not a cryptic error toast.
4. If this device cannot read saved edits, **Needs attention** keeps its last
   verified values and says "Could not read saved edits on this device. Your
   saved edits have been kept." Dismiss all is unavailable until the saved
   queue and conflicts can be read. The reason shows in text under the group header.
5. If dismissing fails, **Needs attention** keeps saying "Dismissal failed. Your
   saved outcomes have been kept." through the background reads until the guest
   presses Retry, which reads the list again. Share guests see the same conflicts
   as Check rows at the top of the Review queue.
6. A cut the host's newer edit overlapped (the server refused it as stale) reads
   "Your cut at 12:04 overlaps a newer edit" with three buttons:
   - **Hear** plays what the timeline holds over those seconds now, with 2 s
     around it. It is disabled, with its reason, on a link that cannot play audio.
   - **Suggest again here** sends a fresh cut over the same seconds and tracks,
     built from the current episode, not the old request. If the host's edit moved
     the audio, those seconds may now be different audio. When there is nothing
     left to cut there, or the episode is not loaded, the row stays and says why.
     The old row goes only once the new suggestion is in (sent, or waiting offline
     like any other); if the host refuses it again, a new row replaces it.
   - **Drop it** removes that row and says "Dropped your cut at 12:04". It stays
     gone after a reload.

   After a row goes, focus lands on the next row, or the previous one, or the
   Needs attention group when none is left (or the queue's progress line when the
   browser has already dropped focus to the page).

A guest whose live connection cannot keep up reconnects through the existing
sync flow. The relay closes that connection instead of silently dropping its
updates. Other guests continue to receive updates. A blocked shared host tunnel
can require all of its guests to reconnect. While the host is actively editing a
live link's timeline, guests see a **Being edited** presence marker over that
range (suppressed when the link is pinned or paused).

---

## 5. Host offline / revoked link

| Situation | Guest experience |
|-----------|------------------|
| Host pauses live updates (`Pause sharing`) | Header status shows **Updates paused** with "Host paused live updates"; the guest keeps reading, listening to, and commenting on the snapshot captured at pause time (live edits and the host's "Being edited" region marker stop arriving) until the host chooses **Resume sharing** |
| Host / tunnel offline | Relay offline page — retry later. The host sees the same state in the Invite sheet (“Reconnecting…” or “Not reachable online”) and in the `podcast tunnel` output. On a record link the page also offers local copies of unsent audio and video, and of a sent video piece a room page marked as not in the project; it cannot send video, and after a video copy it waits a minute before reloading itself, with **Reload page** meanwhile |
| An episode on a live link is playing and needs audio it has not loaded yet, and the host or the link cannot serve it | Playback holds its place, with Pause still shown, and the Player says why: **Host's computer is asleep**, **Link paused for now** (the relay's monthly allowance), **You're offline**, **Can't reach the server**, **Host is busy** (the host answers but nothing has been received for 15 seconds) or **Link is busy**, each with a sentence that says playback resumes by itself. The page asks again with growing waits (about 40 seconds at most, or longer when the server asks for longer) and at once when the host answers again, the live connection returns or the device comes online, then plays on without a reload. **Retry** and any seek ask at once; **Pause** stops the waiting. A short rate limit or a 503 busy answer is waited out without a message; **Link is busy** shows only after three quiet tries. A pinned Viewer or Commenter link plays its published mix and does not hold this way. A turned-off link that the host still answers for ends on the dead-link cover; one the relay no longer routes looks the same as a host that is away |
| The first episode read fails after Review opens | If focus is lost, it moves to the available retry button so the guest can press Enter. Focus on a control still on screen stays there. |
| First visit to a link from an older copy of ShareCut, one the sharing service cannot vouch for | The link opens a short page first: "This link is shared through ShareCut", "Someone shared this from their own computer. ShareCut hasn't reviewed it, so only continue if you know and trust the person who sent it.", and **Continue**. Continue opens the link the guest came for, with the same address and query. It shows once per browser session (closing the browser shows it again), only when the browser is opening the page itself, so the page's own requests, the live connection, audio and agent calls never see it. A link from an up-to-date copy never shows it |
| The host's allowance of online sharing is used up for the month | A recording link works as usual: the room opens and takes reach the host. Any other link's page reads "This link is paused for now" with "Sharing for this link is paused for now because it has reached its limit. Try again later, or ask the person who sent it to check." An open page's live connection closes and its requests answer the same sentence until the month turns. An episode on a live link that is already playing holds where its loaded audio ends and goes on by itself when the pause lifts (the row above). A download still running when the allowance runs out fails instead of ending short as if complete. |
| Host stopped sharing (or a date the host chose on the CLI passed) | With the episode closed: the dead-link cover ("This link doesn't open anything", "Ask the person who sent it for a new link."). With the episode open: the page notices at its next check or at the guest's next action that reaches the server, confirms with one more check, then shows the same cover, stops the sound and hands back any comment, reply or note typed and not sent, with a button to copy it. A busy host, a lost connection or any other error never ends the session. Links never expire on their own |
| Host's review folder is not private to the host's account (another owner, or writable by group or others) | Guest request fails with "The host's review files need attention; ask the host to check them." No path, command or `internal error`. The host sees the folder and fix in the CLI or the owner tools |
| Host's share registry is not private to the host's account (a loose file mode, a foreign owner, an ACL, or a symlink), or its file or directory identity changes during access | Guest request fails with "The host's sharing setup needs attention; ask the host to check it." No path, command or `internal error`. The host sees the exact path and fix in the CLI, Share, or the owner tools |
| Host's review audio is gone (the frozen mix is missing or was deleted) | Audio request fails with "This review's audio isn't available right now; ask the host to republish." Never a path or any part of a folder name. The host sees the missing file's path in the owner tools |
| A pinned Viewer, Commenter or Listen link cannot load its published version or timeline | The cover reads **This published version isn't available** and **Ask the host to publish a new mix and send a new link.** The guest's queued text stays saved. |
| A live-timeline link has no review version to play | The request says "This link's audio isn't available right now. Ask the host to check it." The link answers again once a version is available. |
| Undo or Redo with nothing to move to | The request fails with "There is nothing to undo." or "There is nothing to redo." Never `internal error` |
| Host's project file moved or was deleted | Request fails with "This link isn't available right now; ask the host to check it." Never a path or any part of a folder name |
| Any other deliberate refusal whose host message names a folder or file path | Request fails with "That didn't work; ask the host to check this episode." The guest never reads a path, or half of one |

Product still needs polished “link died” copy and a free-tier story ([Backlog](#/backlog) item 8).

---

## Quick reference

| Guest intent | Need on the token | UI |
|--------------|-------------------|-----|
| Hear the mix + comment | Commenter (default) | ShareCut Studio guest |
| See timeline / transcript | Viewer | ShareCut Studio guest |
| Propose cuts from selected Script words | Live Commenter | ShareCut Studio guest |
| Apply cuts directly, approve cuts | Editor | ShareCut Studio guest (transcript Select, Timeline, inspector) |
| Edit anything the host edits on the episode: transcript, chapters, social clips, effects, cuts (not share links, record rooms, project files, sign-in or keys, publishing credentials, diagnostics, raw stems, custom export folders, deleting the episode, full History diff, rendered seam A/B) | Editor | ShareCut Studio guest |
| Start a pipeline run (steps only, no export; the host's settings apply, and attended runs are the host's to start), see its progress and stop it, the way the host can; starting needs the host's `PODCAST_GUEST_RENDER` opt-in | Editor | ShareCut Studio guest; guest MCP `guest_pipeline_run`, `guest_pipeline_status`, `guest_pipeline_job`, `guest_pipeline_job_cancel` |
| Start the mastered export (the Deliver Files section's Export button uses the host's formats; the agent tools can pick MP3, FLAC or M4A; saved in the project's export folder on the host, then downloaded from the Files list), see its progress, find it again after a reload and stop it (any Editor can stop any export, the host's included); it is the host's export, so it also rewrites the WAV, transcripts, chapters and feed file and replaces same-named files; starting needs the host's `PODCAST_GUEST_RENDER` opt-in | Editor | ShareCut Studio guest (Deliver Files, Export; disabled with a reason while the host's opt-in is off or an export runs. For an empty Files list, export progress replaces the prompt to start an export); guest MCP `guest_export_start`, `guest_export_status`, `guest_export_job`, `guest_export_job_cancel` |
| Edit the project's transcript vocabulary, read the transcript check and mark it checked or waive it (recorded as this link, not the host), preview a find-and-replace, read a word's timing context, and write the transcript files (TXT, MD, SRT, VTT, saved in the project's export folder on the host, not downloaded; the Files section lists them) | Editor | ShareCut Studio guest; guest MCP `guest_transcript_vocabulary_get`, `guest_transcript_vocabulary_put`, `guest_transcript_refine_status`, `guest_transcript_refine_done`, `guest_transcript_refine_waive`, `guest_transcript_replacement_preview`, `guest_transcript_word_timing_context`, `guest_transcript_export` |
| Split a one-track recording into speaker lanes (2 to 8 speakers; ShareCut Studio sends the count only, and the guest MCP tools can also pass names and voice samples), see its progress and stop it, and move a range between sibling speaker lanes; the split is the host's job on the host's computer (a missing speaker model is the host's to download), shows only running, done or failed, and is one undo step in the host's History; starting needs the host's `PODCAST_GUEST_RENDER` opt-in | Editor | ShareCut Studio guest; guest MCP `guest_speaker_split`, `guest_speaker_status`, `guest_speaker_job`, `guest_speaker_job_cancel`, `guest_speaker_move_lane_span` |
| Read the project's edit impact (seconds cut in total and per track, edits applied and pending, the segments behind them) and list its social clip candidates (score, title, review state; whether the host exported one, never where), as the host's report and list show them; the Studio's status bar still shows placeholders for these, so an Editor reads the real values by agent or HTTP | Editor | guest HTTP `…/daw/edit-impact` and `…/daw/social-clips` (no screen yet); guest MCP `guest_edit_impact`, `guest_social_clips` |
| Hear Suggested (agent) | `play` + `view` + `mcp` | `guest_pending_preview` (optional `pad_sec`, 0 to 10 s of audio either side of the edit) → share HTTP WAV/PNG |
| Hear a span (agent) | `play` + `view` + `mcp` | `guest_audition_context` → captions + windowed hum/clip warnings; optional wave/spec |
| Join a record session | record `join` + `monitor` + `comment` | Join sheet / room (`/rec/{token}`) |
| Produce a record session | record `monitor` + `comment` | Join sheet / room (not recorded) |
| Reply / check off actions | Commenter or Editor (`reply` / `action`) | ShareCut Studio guest (same HTTP as the agent) |
| Agent tools | Any role + `mcp` (`--with-mcp`) | External client → `{base}/mcp/{token}/mcp` (SSE `notifications/progress` when `progressToken` is set + guest WS chip) |

---

Guest request failures keep host diagnostics private. Deliberate refusals show
safe detail, including the fixed host-setup line for a registry that is not private,
and a fixed line instead of a message that might name a host path.
This includes escaped Windows paths, encoded slashes, and relative or single-folder
paths. A bare filename such as `A.wav` can still appear in safe detail.
An unexpected failure shows `internal error`. A recording socket
can reconnect after a transient internal failure. A file acknowledged before
landing fails stays saved for a later landing attempt.

## 6. Join a recording session (full-quality recording + mix-minus + saving)

Once joined, the host and the guests hear each other live, and a producer hears them; a guest's Mute silences them for everyone else.

**Setup:** Host mints a record link (`/rec/{token}`, guest role). Guest opens it
on a laptop with headphones, or a phone with or without them. Spec:
[recording-session.md](../../docs/recording-session.md).

```mermaid
flowchart TD
  open[Open record link] --> sheet[Join sheet over the room: name]
  sheet --> devices[Allow microphone, device chip and menu, own level]
  devices --> phones[Headphones answer + storage check]
  phones --> join[Join and record = consent]
  join --> wait[Pill: Waiting for host to start]
  wait --> rec[Live pill: full-quality recording + mix-minus]
  rec --> lost[Alert: Your mic stopped]
  lost --> reconnect[Reconnect mic]
  reconnect --> rec
  rec --> silent[Alert: No sound is reaching the recorder]
  silent --> check[Check mic]
  check --> rec
  rec --> clip[Mic clips: tile badge + alert]
  clip --> rec
  rec --> stop[Host Stop]
  stop --> clipped[Takes tab: your clipped takes, if any]
  stop --> saving[Pill: Saving, or Saving stopped]
  saving --> recovery[Resume saving or Save a copy]
  recovery --> saving
  saving --> staged[Saved to project; this device keeps its copy]
  staged --> opfs[This device's copy clears automatically after confirmed landing]
  staged --> failed[Landing failed; ask host to retry]
  failed --> staged
  opfs --> done[Tracks on host timeline]
```

1. Guest lands on the shared room with the **Join sheet** over it ("Join the
   room", or "Ava is here" once others are in).
2. **Your name**, then browser **Allow microphone** (explicit grant, a direct
   click), then the device chip and menu and your own level with a clip light; nobody
   else's meter is shown. A blocked microphone reads "Microphone blocked" with
   **How to allow**, which retries; a lost device offers **Retry**. Then
   headphones: the **I'm wearing headphones** toggle on a laptop or tablet; on a
   phone **I'm wearing headphones** or **I'm not wearing headphones**, with a
   warning about echo under the pair. A **Storage** row comes first when the storage
   check has a problem. **Join and record**
   stays disabled and names the first open row ("Add your name first", "Allow your
   microphone first", "Put on headphones first" (on a phone, "Say if you're wearing
   headphones first"), "Fix storage first").
   The desktop host's Record stage also shows microphone permission
   status and **Retry** after denial. macOS and Windows point to system
   microphone privacy settings; Linux identifies its WebKit prompt and directs
   blocked users to the supported browser recording path.
   If the name typed is that of someone already in the room, the sheet says
   "Ava is already here. You'll show as Ava (2)." and Join stays available.
3. Room tone is started by the host, not by the guest: when the host fires the
   countdown ("Stay quiet · 1:00"), a guest who has joined records one minute
   automatically and the bed is sent to the host. While it records, the alert row
   counts down ("Stay quiet · 0:42") with a progress bar, **End early** (keeps the
   take if it ran at least 10 seconds, else "Too short, record at least 10
   seconds") and **Cancel**. A guest who joins after the
   countdown sees one alert row before the next take, "Record 1 minute of room
   tone." with **Record room tone** and **Skip** (#2490); it records the same bed
   through the same path, and it does not show during a take, after a skip, or
   after it recorded, including after a reload, unless the host reports it could
   not save the bed. The Devices sheet row tells the guest where the bed has got to:
   "Room tone saved on this device", "Sending room tone to the host…", then "Room tone
   saved to the project" only once the host's project holds it. Until then it reads "Room
   tone sent to the host. It is saved to the project with your first take." (the bed
   waits for the first take of an insert or replace session; that is not a failed save),
   "Room tone sent to the host. The host will choose whether to use it." or "Room tone
   sent. The host kept the earlier room tone." (the host's side, under the live room as soon as the bed is held and again on the ended card: "Ava recorded new room tone
   in this session. Your current room tone stays until you choose." with **Use new room tone**
   and **Keep current**, which disappears while the guest re-records and returns once the new tone is held; neither is a failed save, so the guest sees no error and the poll
   stops). A guest who switches microphones after recording the bed is asked in the
   same row, "You switched microphones. Record room tone again on this one?", with
   **Record again** and **Keep**; a new take on the other microphone is held for the host
   like any later bed, and a reload forgets the question but not the microphone, so sending the same recording again after a reload is still known to come from the same microphone. A **Keep** answer is forgotten by a reload, so a different microphone asks again. The page never says "uploaded". If the
   host received the bed but could not save it, the guest sees "Your room tone reached the
   host but was not saved to the project."; if it could not be sent at all, "Your room tone
   could not be sent. It is still saved on this device." Both offer **Send again**
   (primary), which sends the same recording again from this device without recording
   anything new, and **Record again** (the alert row and the Devices sheet carry the
   same two actions). If the saved recording is no longer on the device the guest sees
   "The saved room tone is no longer on this device. Record it again." with **Record
   again** only. A late guest who reloads gets the prompt again while the host still
   reports the failed save; a guest in the host's countdown round sees the message only
   in the Devices sheet and is not asked again after a reload.
   Producers never record it.
   While this device is not yet in the session or cannot store audio, Record room
   tone stays focusable and says so: "Room tone starts once this device has joined
   the session and can store audio. Wait a moment, then try again; if it stays like this, reload the page."
   **Quiet please.** The host's first Record counts the room in for 3 seconds: every
   pill reads "Quiet please · 3", "· 2", "· 1" and a large numeral sits over every
   tile (hidden from screen readers; one line is spoken, "Quiet please. Recording
   starts in 3 seconds."). The pill then reads "Quiet please" with no numeral until
   the live clock appears, so the room never shows 0. The host can tap Record again
   ("Start now") to start sooner, or turn it off in More ("Quiet please countdown").
   Nothing is recorded for the countdown, and later takes start at once. A guest who
   joins during it and has not accepted does not stop it: the take starts without them
   and they join late (see below)
4. **Join and record is the consent.** The sheet says "You'll be recorded in full
   quality on this device. It saves to Ava's project when the take ends." and its
   **Details** explain that joining means you agree to be recorded. **Not now**
   declines: the room dims under "You're not being recorded." with **Join
   recording**, available while the room waits for a take. This holds before
   the page has reached the room: the sheet closes at once and the host sees
   the decline once the room has answered this page's Join (after a lobby
   reconnect too). After joining, a guest can end consent by leaving the room.
   There is no consent switch. Muting the mic or pausing the take keeps consent
   in place. The recorder is armed on joining and writes **no full-quality
   recording audio** until host Start. The
   room-tone upload waits for consent. The host re-checks consent server-side, per
   take: a full-quality recording chunk needs the guest in that take's
   consented roster, room tone needs current consent, and either miss returns
   `403 consent required` — never trust the client alone.
   Video is held to the take's clock too: a piece of video recording that
   overlaps time before the guest's first consent, or a span they declined, is
   deleted from the host and never added to the project, even if they accepted
   again before Stop.
5. Host Start requires a passed device storage check for the host and
   is enabled when every **recorded guest** currently in the room has consented
   (producers skip this gate), unless the host chooses to start without them: with a
   guest who has not joined, Record opens "Ava hasn't joined and won't be recorded."
   with **Wait** and **Start without Ava**. The host can
   start a solo take with nobody else in the room. A host
   with no room yet sees "No record room yet." with **Create record room**,
   which creates it in place and copies the guest link. A
   guest who rejoins before a new take must pass the device storage check again
   and join again. Saving and download recovery for the previous take stay
   available from the room's alerts. A failed storage check offers **Retry storage
   check**.
6. While a take is live, the guest sees the pill (`m:ss · Take N`), a tile per
   person, and hears "Recording in full quality on this device." and **Hearing the
   room.** from the screen-reader lines. Press **M** for a Marker or type a
   comment (everyone in the room sees it; after land it is an
   ordinary timeline comment on the host). The recorder notes where your mic
   clipped (sample peak) with your full-quality recording, so the flags can
   survive a reload. After Stop, if your mic clipped in a take, the room's Comments
   rail gains a **Takes** tab listing that take with "Ava clipped 2 times" and,
   expanded, the times; a clean take adds nothing, and you never see anyone
   else's clipping. In a room with video, each person whose camera is on and
   who agreed to video shows their live camera in their tile (up to 4 cameras),
   with their voice still from the room; your own camera stays in the preview. A
   person in Audio only, or past the 4-camera limit, keeps a name tile. The
   host's camera is recorded too, straight into their project. With video on, a browser that cannot use device storage shows
  the video size as "not saved to device", never as saved. The camera
  recording is kept as MP4 pieces that each play on their own, and reloading the
  page during a take adds a new piece without replacing the earlier ones. A
  second tab on the same device records its own pieces too, where the browser
  supports Web Locks. If the
  room's build can upload, each piece kept on device storage also gets a small
  record on the device, which an upload marks as sent or stopped. A guest's
  video pieces are sent toward the host's project as the take runs, behind their
  audio. When device storage works, the
  camera panel gives the stored video size as "on this device". After the take,
  once the host's project holds everything the guest sent, the panel reads "Your
  video is in the project." (before that, "Your video has been sent."). The
  guest's browser then deletes its copy of each piece, without asking, while the
  page stays in the stopped room, and the line adds "The copy on this device was
  removed to free space." once none is left. The size line drops "on this device"
  as soon as one is gone. A guest who leaves before the host has placed the video
  keeps the copy on the device, unless it was removed to keep recording on a full
  device. If the host holds a
  piece but could not add it to the project, then once the page has checked and
  nothing else is being sent, held or stopped, the panel reads "Some of your video
  was sent but isn't in the project yet. It is still on this device.", the page
  does not say it can close, and **Save a copy** is offered
  for that piece, while it is on the device, until the room page sees the host has
  it in the project; later
  pages that cannot ask the host keep offering it. A browser with
  reduced recovery warns "Reduced recovery: a crash could lose about the last
  10 seconds." of video. While your full-quality recording is being written, a refresh
   or navigation asks for the browser's native leave confirmation; dismissing
   it keeps the guest in the live take. Browsers require prior page activation
   before they may show that prompt, and they control its wording. PAUSED does
   not show this native prompt. If the tab is closed or crashes during REC,
   audio already written stays on this device (at most the last couple of
   seconds are lost); after Stop, reopen the room link: the room shows the
   saving pill and the alert "We found part of your recording." with **Finish
   saving** (no Join sheet).
7. If the room reports a non-terminal error (for example an action that is not
   possible in the current state), a persistent alert explains it and offers
   **Dismiss**; ended and full-room Covers are unchanged, and a later room
   error never replaces the full-room Cover.
   If the browser's microphone prompt is left unanswered for 10 seconds, the
   Microphone row reads "Still waiting. Check your browser's permission
   prompt." with **Retry**, which asks the browser again; a late answer to the
   first request is dropped.
   If the saved microphone is no longer available, the Join sheet falls back to the
   default input, shows a notice, and resets the saved choice to Default.
   Retry then goes straight to the default input while the saved microphone is
   still missing, and the notice stays even if that Retry fails. Declining or
   leaving the room never restores the dead choice, and a microphone that is
   plugged back in is tried again on the next Retry.
   If the microphone ends involuntarily, your full-quality recording closes its
   current segment and the alert "Your mic stopped." offers **Reconnect mic**. The room
   clock follows the shared take while the alert shows; a failed retry keeps it
   and a live stream clears it. If bringing the mic back hangs while the browser
   already allows it, the attempt gives up after 10 seconds with "The microphone
   didn't respond. Close other apps using it, then try again.", so **Reconnect
   mic** asks again instead of doing nothing.
   Revoking browser mic permission also shows the alert,
   even if the stream hook clears its loss flag.
   Stop clears the mic-loss alert but keeps recovery for an incomplete
   full-quality recording.
   If the microphone stays connected but about 5 seconds of silence or no
   audio reach the recorder while recording (not paused or muted), a persistent
   "No sound is reaching the recorder." alert with **Check mic** appears.
   Real audio, or a Check mic that finds a running,
   unmuted microphone, clears it. A sleeping or throttled tab restarts the
   5-second wait instead of alarming. That 5-second wait starts once the recorder is attached, and restarts if it reopens. A recorder that has not attached after 10 seconds shows the same alert. Check mic with no recorder attached reopens it and says so if that fails. If the alert returns after Check mic, it adds unmute-or-reconnect guidance until audio arrives. On the host the alert shows in the Record stage room, with no dismiss, and the stage status keeps the same capture state. Hardware checks for this alert are listed in the recording-session golden-ear checklist.
   Reconnect opens a new segment at the current room clock; if a selected device was
   unplugged, recovery can use the default available input. In the Join sheet,
   microphone loss disables Join and record until recovery.
   Start waits for the host's microphone while nobody else would be recorded. If
   it is denied or missing during REC, the alert "Your mic isn't being recorded."
   with **Reconnect mic** appears, and the Record stage
   shows the reason with an actionable Retry, and shows local capture as failed, or
   waiting while a retry is acquiring the microphone. A successful Retry restores the live capture
   state without discarding existing segments of the full-quality recording.
   On rejoin, a transient storage error on this device halts capture and says
   the device can't store the recording; it never restarts at segment one and
   overwrites a kept full-quality recording.
   During a healthy host take, the persistent transport control has a red dot,
   REC, and a running clock on desktop; phone keeps the same control in a row
   above every mode body. Reduced-motion settings keep
   the dot still. The control opens the Record stage. PAUSED and local
   capture failure remain explicit states rather than a healthy REC dot.
   If the host's connection to the record room drops mid-take, the control
   reads "REC (reconnecting)" without the dot until the socket returns (not
   while the page is still making its first connection).
   After Stop, microphone loss no longer stays on the host stage, unless Start
   waits for that microphone. A take where
   the host never captured a full-quality recording warns "No full-quality
   recording was captured", even if the mic never became available. If a host record command (Start, Pause, Resume, Stop,
   Land) fails, the failure shows in the Record stage when it is up, is announced and kept for the stage elsewhere; the stage shows it
   without announcing it a second time. The next record command or a project
   change clears it.
8. Host Stop. During a long take, full-quality capture rolls into the next
   local segment at the 20-minute encoded-audio boundary without requiring
   anyone to pause or resume. A completed segment can save to the project
   while the take continues recording; the take remains live until the host
   stops it. The final segment saves after Stop.
   The Record stage dock has one Record button (Record, then Stop
   take while recording by holding it, Resume recording while paused) and Pause
   beside it (a paused take swaps Pause for **Stop take** beside Resume); **More** has no Stop. A small "Hold to stop" caption shows
   under the Record button whenever the take is live and the button is not busy; a tap emphasises it for 2 s. Stop asks once ("Stop
   this take? Recording ends for everyone in the room.", **Keep recording** or
   **Stop take**). There is no Land button: each saved recording lands on its
   own once its file ACK arrives, and a failed land shows **Retry** on the take's
   row in the Takes tray. A person whose device recorded nothing reads "Nothing
   recorded on their device", and one whose mic left a hole of 1.5 seconds or more
   reads "Kept 0:41 of 1:00 · 0:19 missing"; once everything is settled the pill
   reads "Saved 1 of 2" (needs you), not Saved. Retry is disabled with its reason
   before the first take and while a take is open. The native
   leave warning stays
   until your full-quality recording finishes writing its final file, then
   clears. The guest's pill reads "Saving · N%" while the file uploads and "Saved"
   once the host holds the verified file; their own tile shows the same state. The
   room asks the guest to keep the tab open (Leave is held while the upload moves,
   while the host has the file but this device's copy has not been read yet, or
   the file finishes writing, and says why when pressed). During a take Leave opens
   after the host has been gone for 60 seconds, with a warning that leaving stops
   recording on this device and asks the guest to keep the page open so it can reach the host. Once the host holds
   the file the dock reads "Saved to project. You can close this page." with
   **Done**, which leaves the room. In a room with video, that waits for the
   video too: while it sends or waits the pill reads "Saving · N%" and the dock
   "Saving video · N% · keep this page open" ("Video not sent yet · keep this page open" while it is queued and the
   page is offline), and while it is held, stopped or not yet checked the pill reads
   "Recording ended." The dock then reads "Video not sent yet · keep this page
   open" while it is held, "Video not sent · still on this device" while the host
   is not set up to receive video, or "Video couldn't be sent · let {host} know"
   when it stopped. While any unsent piece is only on this page, a held video
   reads "Video only on this page · keep it open" and a stopped one "Video only
   on this page · let {host} know". Leave stays available when only video is left. After the
   take, while video is sending or waiting, is held for any reason other than a
   host that is not set up to receive it, or exists only on the page, it asks first, "Some of your video is
   still on this device. The host doesn’t have it yet." or "Some of your video is
   only on this page. It will be lost if you leave.", with **Finish sending** and
   **Leave anyway**; **Done** after a short take asks the same, and the browser
   asks before a refresh or close. The left and ended covers say that video is
   still on this device or is gone, or that it couldn't be checked, instead of
   saying the page can be closed.
   Video that has not been sent and is stored on the device can be copied off it;
   video held only on the page cannot. Under the
   room's send line, between takes, a list headed "Unsent video on this device
   (2 parts)" opens when the send is held or stopped, or the room learns that a
   sent piece could not be added to the project (it is then headed "Video to
   save from this device"), and otherwise stays closed while it sends or waits;
   on the left and ended covers it is open. After the
   room has ended, reopening a link that still reaches Studio shows "This link
   doesn't open a room", which lists the unsent video, and any piece marked as
   not in the project, stored for this site in this browser with the same
   **Save a copy** and says a recovery link sends audio only. The guest can
   download confirmed unsent audio and send it to the host. A browser that
   never heard of a removal may suggest asking for a recovery link even
   though the host cannot make one for a removed guest. Through Studio's
   online sharing, an ended link shows the "Studio not open yet" page instead,
   which lists the same video with **Save a copy** too. Each row
   names the take, part, times and size with **Save a copy**, which opens the
   share sheet on a phone or tablet and downloads elsewhere. The copy has no
   sound. The browser cannot confirm that a download finished, so the page says
   "Check your downloads. Keep this page open until the video has finished
   downloading." and never that the video is saved. A copy changes nothing about
   what is sent. **Check again**, shown when not all of the video could be read,
   announces that line again if it still cannot, and otherwise, if it still has
   focus, moves focus to the list's heading, or, with no row left, to "There's no video to
   save from this device." When a take stopped with no audio held on this
   device (for example the microphone ended before it began), the dock reads "Take N
   wasn't recorded on this device. Let {host} know." with **Done**, the own tile reads
   "Not recorded" and the tab "Take not recorded"; an earlier take's Saved never
   stands for it. When the mic stopped for 1.5 seconds or more of a take, the dock reads
   "Part of take 1 is missing. 12:40 of 15:02 is saved to the project. Let {host}
   know.", the own tile and pill "Part missing" and the tab "Part of take missing";
   it never reads Saved or "You can close this page.", and when several takes are
   affected the dock names the worst one. A screen reader hears the dock's line
   from the room's polite live region, which is in place before the take stops. Who joined or left is read from a polite roster note that clears itself 5 s after it is announced. Tapping Not now and then Join again in the
   same take does not hide a mic loss from before the re-join, and a take whose only
   segment was cut short on this device reads like one with no audio. After the host ends
   the room, the session-ended cover reads the same outcome from the last
   acknowledgements: it names a take with no audio or a missing part (every such
   take, in take order, when more than one came up short), and only a guest
   whose takes the host holds in full reads "Thanks for recording."; while the
   device is still being checked it reads "Checking what reached {host}'s
   project…", and a screen reader hears the outcome when it settles. A screen
   reader hears each segment start and finish politely, not each chunk; the guest
   room shows no chunk counts. For an incomplete or stalled take the alerts offer
   **Resume saving** and **Save a copy** ("Saving stopped.", which network trouble raises only after 30 s of failed retries, and never raises for a saved guest, including a saved guest whose device scan cannot be read), or **Finish saving**
   ("We found part of your recording."; while recovery is available, the guest's pill and own tile read "Finish saving" instead of "Saving stopped" / "Couldn't save", and the host sees who needs to press **Finish saving**). The host's Record stage shows "Saving to
   project…" then "Saved to project" for every recorded participant and segment.
   The ZIP contains only confirmed segments still on this device,
   plus `room-tone.wav` when this device still holds
   your room-tone bed. This device's copy stays in browser storage
   (`Sharecut Recordings/`) until a fresh host status confirms the segment is
   on the timeline.
   The finalized WAV is then reclaimed only when its SHA-256 and byte length
   match both local completion metadata and the landed host status. A mismatch
   or older marker keeps this device's copy and shows a download warning alongside
   saving progress or landing errors, with one set of recovery actions. A landed
   take whose copy is still on this device does not claim it was cleared. Its
   small completion marker remains to preserve segment numbering; recovery
   downloads skip cleared segments rather than reporting them missing. If
   landing fails, the guest sees "Saved to project, but not on the timeline
   yet." and keeps this device's copy while the host uses **Retry** on the take row. The Join sheet and the host Record stage warn when browser storage
   headroom is low or cannot be estimated; this advisory never blocks recording.
   If a rejoin finds a readable partial segment with confirmed timing,
   the room also offers **Finish saving** and announces what it recovered.
   The page explains when a file is empty or unreadable. It cannot
   reconstruct samples that never reached storage.
9. If the host laptop drops during REC: reconnect the same link (lease reuse);
   the full-quality recording keeps growing ("Host offline: still recording
   locally.") and segments that already closed retry saving to the project; the
   open segment can be sent once it closes and its timing is confirmed. If the host is gone for **10 s or more**, the take is forced
   **PAUSED** when they return (host must Resume; guests see the usual PAUSED
   indicator). A shorter blip stays REC and does not restart the host's full-quality
   recording. A
   sidecar crash that never sent Leave still pauses on the next host Join.
   Reminting a new room while REC/PAUSED is refused until the take is Stopped.
   An unfinished upload counts as saving until 10 minutes pass after the guest's latest
   trusted Stop, saved chunk or rejoin. A removed guest who may still send gets
   the same window from the removal.
   The host sees you disconnect after your last room tab closes. Closing one
   guest tab leaves another tab joined as the same guest connected.
   If the host removes a guest, that guest's live room connection closes and
   stops receiving room events or sending signal, heartbeat, and comments;
   other guests remain in the room. The browser does not auto-rejoin after a
   removal close, and a reload retains the revoked identity. The host's removal
   closes that invite link to new people ("Invite link closed"); guests who
   already joined keep their saved lease, and new people need a fresh link.
   A page that hears of the removal, or is reloaded after it, sends what was
   recorded before the removal by itself, for 24 hours: the ended page reads
   "Saving · 40% · keep this page open", then "Saved to project. You can close
   this page." A page that has not heard of it (left with
   **Leave and finish later**, or cut off from the room) keeps sending what it
   has finished. A page that heard of the removal sends the audio, then the
   camera video. The video is sent in whole fragments, so a removal during
   recording can leave up to a few seconds before it behind (video recorded before
   a Pause or a Stop goes whole), and the page then reads "Saved to project,
   except the end of your video, which is still on this device. You can close
   this page." with the copies to save. The server accepts only what was recorded
   before the removal. **Save my recording** saves confirmed audio, so a
   removed guest whose device holds only video is
   not offered it: the page says their video is on this device and to save a
   copy of each part below and send the files to the host (only save them, once
   the host refused them). Where browser storage can't be read, the page says
   so. While the send runs or something is unsent, closing the page asks first.
   A guest agrees to recording at Join. Their only way to end that consent
   is to leave. After Leave or removal, recording requires a valid new Join.
   Time outside their participation does not count as missing audio.
   If the recorder detects a gap, even a short one, the open room warns the
   guest, for example, "Part of your audio is missing from take 1." After Stop,
   **Part missing** distinguishes a partial take from a complete save. The
   guest can keep recording in the same take when capture timing is reliable
   again and the room still permits recording. The warning stays on this page.
   When more than one take came up short,
   the dock line and tab title speak for all of them, naming the takes in
   the dock line, not only the worst one. The pill and own tile keep the
   worst take's word, so they agree with each other. The host should wait for
   "Saved to project" before removal when those parts matter.
   Removal during REC stops microphone capture, then sends the earlier audio.
   When it cannot, the Cover reads
   "Your recording didn't finish saving" for the full-quality recording kept on this
   device, with **Save my recording** and **Try saving again** once capture has
   settled and the device holds confirmed audio, and no Join again (a guest
   removed while away reaches this Cover only after pressing Join again on the
   Cover they left on). A naturally expired lease can start a fresh
   guest identity in the still-open room, unless someone who joined through the
   same link was removed; then the guest sees "Invite link closed" and needs a
   fresh link from the host. When that guest still holds a confirmed take on this
   device, the same Cover offers **Save my recording** and **Try saving again**
   (again only once capture has settled). The Join lease check and host removal
   use one room decision so removal cannot look like ordinary lease expiry.
   The host Record stage points to Share through **Invite and links…**. There the
   closed guest or producer invite cannot be copied for newcomers; **Replace
   guest invite** / **Replace producer invite** mints and copies a link for the
   same room and role. Existing valid leases on the old link continue working.
9. In the native desktop app, a host or recorded guest who closes the window
   during REC, PAUSED, or finalizing sees a role-specific confirmation. The
   host warning says closing stops the session for everyone; the guest warning
   says it can lose that guest's full-quality recording. This protects the native window
   close request while the take is still recoverable, without sending a remote
   close command. On macOS, the app menu and **Cmd+Q** use the native
   confirmation path. Dock **Quit** and OS shutdown can bypass the app menu
   and remain best-effort paths.

   If this device can't keep writing the full-quality recording, the client
   stops claiming that it is safely saved on the device, preserves finalized
   segments, and shows the alert "This device couldn't save the recording." with
   **Retry recording**.
   The host resumes or starts a take before Retry when needed. Retry starts a
   new segment only after the failed writable closes or its bounded close
   deadline passes, so the leave guard holds until then; a failed open segment
   can export as a `-partial` WAV only when its audio is readable and the
   room has confirmed its timing. A storage stall
   says this device's storage couldn't keep up.
   Retry places the new segment at the current recording clock. After Stop, an incomplete segment stays on this device
   for recovery but does not hold Leave once complete segments are saved.
   A metadata-free partial is eligible for cleanup seven days after its last
   write. When a room is stopped and capture settles, background cleanup scans
   all rooms on this device, including older rooms. It does not delay saving
   or status checks. When you revisit an expired segment, the room says its
   copy on this device expired, and the segment number remains reserved. An active
   capture or recovery download holds an origin-wide lock so cleanup cannot
   delete its WAV. If Web Locks are unavailable, cleanup leaves WAVs in place.
   Pending metadata and finalized WAVs follow their separate recovery and
   landed-file rules.

**Getting a local copy while Studio is offline.** Open the link in the
browser and on the device used to record. Even after a crash the guest can
download [confirmed audio](../../docs/recording-session.md#decision-local-copies-contain-only-confirmed-audio)
right away. If the device missed a Pause or Stop and part of the recording
is confirmed, **Download available audio** saves that portion. The page explains that
more audio is saved on this device, waiting for room confirmation. If
everything is waiting, there is no audio download yet.

Keep this browser's data. If the link is still valid, keep the page open
or reopen the link in that browser when the host is back.
The room checks which parts were on the record before making them available.
If the room never comes back, those pending parts may remain unplayable.
Downloading a copy does not send anything to the host.

**Not in shipped builds:** sending from a recovery page while the host is away
(temporary storage) is built but dormant; the rules are in
`docs/guest-inbox.md`.

**Success:** Guest joins (consents), appears on the host roster, sees the live and paused pill, hears
the mix-minus, records a full-quality recording on their device, and sees
"Saving to project…" turn into "Saved to project" for each segment. Timeline
landing copies the saved recordings into `raw/`, places them on the timeline and
reports landed or land-failed state. When a disconnected guest misses a
pause, the confirmed audio before and after it can be saved separately.
Only the landed state lets this device clear a confirmed copy. A segment
whose staged host copy went missing before reaching
raw/ reports land-failed (never landed), so the guest keeps the copy; `land_failed_ns`
remains in the existing upload manifest across reconnects, and Retry does not
discard staged parts. Landing also compares
sample-count vs recording-clock duration (`drift_ms`; unknown is `null`).
`|drift| > 50 ms` or a missing `session_start` sets `align_fallback` as a
post-transcribe `align_tracks` hint. Live comments and Markers land as ordinary timeline comments.
A full-quality recording or room-tone bed that gets saved again or revoked while landing is registering it is
never reported landed; its earlier project registration is rolled back instead. If that rollback
write itself fails, it is saved and retried automatically on the next land, and the track's media is
moved off the stale file meanwhile. Overlapping lands (an ACK auto-land and a Land click) each re-read the saved project first, so neither drops the clips or live comments the other landed.

**Automated check:** the Playwright US-1 scenario (`gui/web/e2e/record-lobby.spec.ts`, "records a remote interview end to end") walks this journey in three browsers. The Playwright US-2 scenario (`gui/web/e2e/record-host-reconnect.spec.ts`) drops the host mid-take: the guest keeps recording with the alert "{Host} dropped. You're still recording on this device.", and after a long drop the take returns PAUSED until the host resumes. The full-quality recording capture → saving → landing path also runs on Chromium and Playwright WebKit in the compat core flow ([browser acceptance matrix](../../docs/testing-ci.md#browser-acceptance-matrix)); Firefox is not covered.

The host can correct a person's track before accepting a staged session. By default an assistant's correction with `record_assign_track_tool` waits for the host. If Accept finishes first, a concurrent track correction refuses and leaves the accepted recordings unchanged. A correction that finishes first is included when the host accepts. A replace follows a moved person, and goes back to their old track once no staged take or bed of theirs is left, unless a staged take or bed sits on either track or another person holds it by choice or by an acknowledged take still to be staged; the moved person's own pin or take does not block it. A removed person's room-tone recording with no saved take is not landed, so it adds no track, and a removed person with nothing staged, placed or left to land no longer holds their track against a rejoiner. See [Returning people](../../docs/recording-session.md#returning-people-which-track-a-person-lands-on).

---

## 7. Produce a recording session (Join sheet + silent mix-minus)

**Setup:** Host mints the **producer** `/rec/{token}` for the same room
(`session_id`). Producer opens it on a laptop. Spec:
[recording-session.md](../../docs/recording-session.md).

```mermaid
flowchart TD
  open[Open producer record link] --> sheet[Join sheet over the live room: name]
  sheet --> wait[Join to listen; wait for host Start]
  wait --> rec[Listen to mix-minus of all recorded peers]
  rec --> note[Leave a live comment or Marker]
  note --> stop[Host Stop]
```

1. Producer lands on the same room with the Join sheet (name, **Join to listen**: "You'll listen and comment. You won't be recorded."). The sheet's title says who is there, and behind it the room is live, with its status pill and tiles. Once the room has counted the producer, the sheet says "The room can see that someone is looking in." under the listen line, and the host and the guests see "Someone with the producer link is looking in" while the producer looks (the producer's own page does not count itself). **Not now** ends the look and leaves no room behind the bar. If the host has removed someone who joined through this link, the server refuses a look that opens afterwards and closes one that is already open; a producer whose device holds a saved place sees no room behind the sheet, and **Join to listen** sends Join with that place, while one without a saved place sees the Invite link closed cover, whichever check closed the look; a revoked or reminted link shows the ended cover instead. They appear in the room's listening row once they press **Join to listen**, and the looking-in line drops them in the same moment (it goes if they were the only one looking). They stay in the listening row only while they are connected: a producer who leaves drops off the row for everyone, and a producer's own page keeps their avatar. On the host page a screen reader hears when someone joins or leaves the room.
2. No `getUserMedia`, no consent, no room tone, no full-quality recording, no saving panel,
   no mic meter or clip alert.
3. Host Start does not wait on the producer.
4. During REC/PAUSED they see the tiles and pill and **Hearing the room.**
   Press **M** for a Marker comment, or type a comment — the host and producer see
   all live comments, as do other guests.
5. If the host drops, they reconnect — they are not recording.

**Success:** Talent sees the producer among the people in the room; the producer never appears
as a recorded track. Live comments from the producer are visible to the host.
Guests see the producer's markers and text comments.

---

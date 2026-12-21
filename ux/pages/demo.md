# See the UI — ShareCut Studio UX demo

Always-on reference for what ShareCut Studio shows. Two layers:

1. **Screenshots on this site** (below) — visible without installing anything.
2. **Live fixture in the repo** — open locally to click through the real shell.

> Host screenshots cover the phone's Review stage, Timeline and Script, and desktop. Guest screenshots show **ShareCut Studio guest** on a Commenter link (the default role).

## Open the live demo (local)

```bash
git clone https://github.com/calebn/sharecut-studio.git
cd sharecut-studio
./install.sh && uv sync --extra gui
cd gui/web && npm install && npm run build && cd ../..
podcast gui --project tests/fixtures/sharecut_ux_demo/episode.sharecut
```

Fixture path: [`tests/fixtures/sharecut_ux_demo/`](https://github.com/calebn/sharecut-studio/tree/main/tests/fixtures/sharecut_ux_demo)

### Guest share against the fixture

```bash
# Terminal A — GUI with a share registry (use a free port)
export PODCAST_SHARE_REGISTRY=/tmp/podcast_ux_demo_shares.sqlite
podcast gui --project tests/fixtures/sharecut_ux_demo/episode.sharecut --port 8777

# Terminal B — publish review mix + create tokens
PODCAST_SHARE_REGISTRY=/tmp/podcast_ux_demo_shares.sqlite \
  python3 scripts/ux_demo_prepare_shares.py --base-url http://127.0.0.1:8777
# Open the printed ShareCut Studio guest (Commenter) URL
```

Or refresh all Pages PNGs (host + guest): `make ux-demo-screens` (defaults to port **8777** so a local `:8766` GUI does not block Playwright).

Regenerate showcase data:

```bash
python3 scripts/build_ux_demo_fixture.py
make ux-demo-screens   # refresh Pages screenshots
```

## What the demo seeds

| Surface | Seeded data |
|---------|-------------|
| Listen | Two timeline comments + action item |
| Timeline | Pending word-removal overlay, chapters, levels envelope |
| Text | Low-confidence “delighted”, suppressed “uncle” |
| Review / More | Pending review cut |
| Mix / FX | Audition Full mix/Edited stems/Original in transport; volume envelope on the Volume envelope layer |
| Social | One clip candidate |

Audio is **symlinked** from `aligned_dialogue/raw` so the demo stays on the same stems as CI smoke.

In the phone's Script view, double-tap a word to open Fix text.
The text field and **Apply** fit in the initial sheet, including at 320×568.
Scroll for Suppress, Ignore, timing, and Play. **End index** still supports
phrase correction.
When the fix is a name, the toast offers **Add to word list**.
Going back in History past that fix offers **Remove from word list** on the Went back toast.
In Prepare, Help the transcriber lists those words under **Word list**, with Remove and Undo.
**Apply to transcript** fixes the words already in the transcript in one undoable step.

## Screenshots — host

![Phone Review stage](../assets/screens/phone-listen.png)

![Phone Timeline mode](../assets/screens/phone-timeline.png)

![Phone clip Inspector with numeric source timing and nudge controls](../assets/screens/inspector-numeric-controls.png)

![Phone Script view](../assets/screens/phone-text.png)

![Desktop shell](../assets/screens/desktop-shell.png)

## Screenshots — guest share

![ShareCut Studio guest on phone](../assets/screens/guest-sharecut-phone.png)

![ShareCut Studio guest on desktop](../assets/screens/guest-sharecut-desktop.png)

If images are missing after a fresh clone, run `make ux-demo-screens` (needs GUI extra + Playwright Chromium).

Annotated FigJam wireframes are optional; until a linked board exists, use [Screens](#/screens) ASCII + [Guest journeys](#/journeys).

## Related

- [Screen inventory](#/screens) — display schemas
- [Guest journeys](#/journeys) — step flows
- [Domain glossary](#/glossary) — field map
- Engineer mobile IA: [docs/gui-mobile.md](https://github.com/calebn/sharecut-studio/blob/main/docs/gui-mobile.md)

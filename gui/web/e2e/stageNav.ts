import { expect, type Locator, type Page } from "@playwright/test";

/**
 * Stage-level navigation for specs. Every helper here says what the spec wants
 * (open the comment queue, open the palette) and none of them names the
 * chrome that gets there. It drives the stage frame: the Stage bar in
 * the App header (the tab bar on a phone), the Project menu, the Edit stage's
 * eye popover, and the Player's hear menu.
 *
 * Browsers keep Mod+1 to Mod+9 for their own tabs, so stages are switched by
 * clicking the Stage bar, never by key.
 */

export type Stage = "record" | "prepare" | "edit" | "review" | "deliver";

export type Panel =
  | "transcript"
  | "history"
  | "queue"
  | "pipeline"
  | "comments";

export type ProjectDialog = "share" | "record" | "palette";

export type Audition = "mix" | "fx" | "raw";

const STAGE_LABEL: Record<Stage, string> = {
  record: "Record",
  prepare: "Prepare",
  edit: "Edit",
  review: "Review",
  deliver: "Deliver",
};

/** Where each panel lives: its stage and, for History, its sheet. Review is the Queue alone for every role, comments included; `comments` stays as an alias of it. */
const PANEL_HOME: Record<Panel, { stage: Stage; sheet?: "history" }> = {
  transcript: { stage: "edit" },
  history: { stage: "edit", sheet: "history" },
  queue: { stage: "review" },
  pipeline: { stage: "prepare" },
  comments: { stage: "review" },
};

const AUDITION_LABEL: Record<Audition, string> = {
  mix: "Full mix",
  fx: "Without mix processing",
  raw: "Original",
};

export async function isPhoneShell(page: Page): Promise<boolean> {
  return (
    (await page
      .locator("html")
      .getAttribute("data-shell")
      .catch(() => null)) === "phone"
  );
}

/** The Stage bar tab for `stage`: in the header, or the tab bar on a phone. */
export function stageTab(page: Page, stage: Stage): Locator {
  return page
    .getByRole("tablist", { name: "Stages" })
    .getByRole("tab", { name: new RegExp(`^${STAGE_LABEL[stage]}\\b`) })
    .first();
}

/** Wait for the frame to be up and the first stage to be showing. */
export async function waitForFrame(page: Page): Promise<void> {
  await expect(page.locator(".stage-frame")).toBeVisible();
  await expect(page.getByRole("main")).toBeVisible();
}

/** Go to `stage` by its Stage bar tab and wait for it to be the open one. */
export async function goToStage(page: Page, stage: Stage): Promise<void> {
  // A window too short or too narrow for the tab bar folds it into the
  // header's Stage menu, and the fold is decided by measuring the frame, so it
  // can flip while the page settles. Retry the whole step against whichever
  // control the frame shows now. Every read that waits carries its own
  // short timeout, so one on a control the fold just removed cannot use up the
  // retry budget. The budget is 30 s because a loaded WebKit runner can stall
  // the page for 10 s or more inside a single attempt.
  await expect(async () => {
    const menu = page.getByRole("button", { name: /^Stage menu, / });
    const tab = stageTab(page, stage);
    await expect(menu.or(tab)).toBeVisible({ timeout: 2000 });
    if (await menu.isVisible()) {
      const label = await menu.getAttribute("aria-label", { timeout: 2000 });
      if (!label?.endsWith(STAGE_LABEL[stage])) {
        await menu.click({ timeout: 2000 });
        await page
          .getByRole("menuitem", {
            name: new RegExp(`^${STAGE_LABEL[stage]}\\b`),
          })
          .click({ timeout: 2000 });
      }
      await expect(menu).toHaveAttribute(
        "aria-label",
        `Stage menu, ${STAGE_LABEL[stage]}`,
        { timeout: 2000 },
      );
    } else {
      const selected = await tab.getAttribute("aria-selected", {
        timeout: 2000,
      });
      if (selected !== "true") {
        await tab.click({ timeout: 2000 });
      }
      await expect(tab).toHaveAttribute("aria-selected", "true", {
        timeout: 2000,
      });
    }
    await expect(
      page.getByRole("main", { name: STAGE_LABEL[stage] }),
    ).toBeVisible({ timeout: 2000 });
  }).toPass({ timeout: 30_000 });
}

/**
 * Open a project as its host and land on `stage` (Edit by default). A project
 * opens on the stage it needs next (Review while edits wait for a decision), so
 * a spec that drives the timeline says where it wants to be.
 */
export async function openProject(
  page: Page,
  projectPath: string,
  options: {
    stage?: Stage;
    query?: string;
    projectReadyTimeoutMs?: number;
  } = {},
): Promise<void> {
  await page.goto(
    `/?project=${encodeURIComponent(projectPath)}${options.query ?? ""}`,
  );
  await waitForFrame(page);
  // The Save indicator mounts once the project has loaded, which is also when
  // the landing stage is picked; a stage chosen before that gets overruled.
  await expect(saveStatus(page)).toBeAttached({
    timeout: options.projectReadyTimeoutMs,
  });
  await goToStage(page, options.stage ?? "edit");
}

/** Open a host project and wait for playback preparation and its initial save. */
export async function openProjectWithPreparedPlayback(
  page: Page,
  projectPath: string,
): Promise<void> {
  const [response] = await Promise.all([
    page.waitForResponse((candidate) => {
      const url = new URL(candidate.url());
      return (
        candidate.request().method() === "GET" &&
        url.pathname === "/api/proxy/manifest" &&
        candidate.ok()
      );
    }),
    openProject(page, projectPath),
  ]);
  const error = await response.finished();
  if (error) throw error;
  await expect(saveStatus(page).getByRole("button")).toHaveAccessibleName(
    "Saved",
  );
}

/**
 * Reload the open project and wait until the frame is up and the landing stage
 * has been picked, so a stage the spec goes to next is not overruled by it.
 */
export async function reloadProject(page: Page): Promise<void> {
  await page.reload();
  await waitForLanding(page);
}

/** Wait for the frame to be up and the landing stage to have been picked. */
export async function waitForLanding(page: Page): Promise<void> {
  await waitForFrame(page);
  await expect(saveStatus(page)).toBeAttached();
}

/**
 * A window too short or too narrow for the Edit rows folds the surface switch
 * and the timeline corner behind the header's Tools button. Open its sheet when it
 * is there; the controls it holds are then visible. A `control` already on the
 * screen needs no sheet. Returns whether it opened.
 */
export async function openToolsIfFolded(
  page: Page,
  control?: Locator,
): Promise<boolean> {
  if (control && (await control.isVisible())) return false;
  const button = page.getByRole("button", {
    name: /^Tools(, (Timeline|Script))?(, range armed)?$/,
  });
  if (!(await button.isVisible())) return false;
  const sheet = page.getByRole("dialog", { name: "Tools" });
  if (!(await sheet.isVisible())) {
    await button.click();
    await expect(sheet).toBeVisible();
  }
  return true;
}

/** Close the Tools sheet after a control inside it was used, if it is open. */
export async function closeTools(page: Page): Promise<void> {
  const sheet = page.getByRole("dialog", { name: "Tools" });
  if (await sheet.isVisible()) {
    await sheet.getByRole("button", { name: "Close", exact: true }).click();
    await expect(sheet).toBeHidden();
  }
}

export const phone = {
  /**
   * The phone shows one Edit surface at a time. `listen` has no surface of its
   * own now: it is the Review stage, where the Player and the comments are.
   */
  async show(page: Page, mode: "listen" | "timeline" | "text"): Promise<void> {
    if (mode === "listen") {
      await goToStage(page, "review");
      return;
    }
    await goToStage(page, "edit");
    // Only the phone has one Edit surface at a time; wider shells show both.
    if (!(await isPhoneShell(page))) return;
    const name = mode === "text" ? "Script" : "Timeline";
    // A resize (a text-size change, the Action bar dock) folds the switch behind
    // Tools a few frames later, so look again until it settles.
    await expect(async () => {
      const folded = await openToolsIfFolded(page);
      const toggle = page
        .getByRole("group", { name: "Edit surface" })
        .getByRole("button", { name, exact: true });
      if (
        (await toggle.getAttribute("aria-pressed", { timeout: 2000 })) !==
        "true"
      ) {
        await toggle.click({ timeout: 2000 });
      }
      await expect(toggle).toHaveAttribute("aria-pressed", "true", {
        timeout: 2000,
      });
      if (folded) await closeTools(page);
    }).toPass({ timeout: 20_000 });
  },
  showTimeline: (page: Page) => phone.show(page, "timeline"),
  showText: (page: Page) => phone.show(page, "text"),
  showListen: (page: Page) => phone.show(page, "listen"),
  /** The phone's Mix button on the Edit stage; returns the Mix sheet. */
  async openMix(page: Page): Promise<Locator> {
    await goToStage(page, "edit");
    await page.getByRole("button", { name: "Mix", exact: true }).click();
    const sheet = page.getByRole("dialog", { name: "Mix", exact: true });
    await expect(sheet).toBeVisible();
    return sheet;
  },
  /** The More hub is gone; the project menu is the nearest thing to it. */
  async openMore(page: Page): Promise<void> {
    await openProjectMenu(page);
  },
};

/** Open `panel`: its stage, then its sheet. */
export async function openPanel(page: Page, panel: Panel): Promise<void> {
  const home = PANEL_HOME[panel];
  if (panel === "transcript" && (await isPhoneShell(page))) {
    await phone.showText(page);
    return;
  }
  await goToStage(page, home.stage);
  if (home.sheet === "history") {
    await openHistorySheet(page);
  }
}

/** Open the History sheet from the header's Undo (a right-click does it). */
export async function openHistorySheet(page: Page): Promise<Locator> {
  const sheet = page.getByRole("dialog", { name: "History" });
  if (await sheet.isVisible()) return sheet;
  await page
    .locator(".sys-header-history")
    .getByRole("button", { name: /^Undo/ })
    .click({ button: "right" });
  await expect(sheet).toBeVisible();
  return sheet;
}

/** The Save indicator in the App header. */
export function saveStatus(page: Page): Locator {
  return page.locator(".sys-app-header-host .sys-save").first();
}

/** The Project menu button in the App header. */
export function projectMenuButton(page: Page): Locator {
  return page.locator(".sys-header-project");
}

export async function openHeaderMore(page: Page): Promise<Locator> {
  const menu = page.getByRole("menu", { name: /^(More|Stages)$/ });
  if (await menu.isVisible()) {
    return menu;
  }
  await page
    .locator(".stage-frame-header")
    .getByRole("button", { name: /^(More|Stage menu)/ })
    .click({ timeout: 10_000 });
  await expect(menu).toBeVisible();
  return menu;
}

/** Open the Project menu (the header's title button) and return it. */
export async function openProjectMenu(page: Page): Promise<Locator> {
  const menu = page.getByRole("menu", { name: "Project menu" });
  if (await menu.isVisible()) {
    return menu;
  }
  await projectMenuButton(page).click();
  await expect(menu).toBeVisible();
  return menu;
}

/** Dialog rows and the Project menu item that opens each. */
const MOVED_MENU_ITEMS: Record<string, ProjectDialog> = {
  "Share…": "share",
  "Commands and shortcuts": "palette",
};

export function deliverPage(page: Page): Locator {
  return page.getByRole("region", { name: "Deliver" });
}

export function deliverRow(page: Page, title: string): Locator {
  return page
    .getByRole("navigation", { name: "Deliver outputs" })
    .getByRole("button", { name: new RegExp(`^${title} ?,`) });
}

export async function openDeliverOutput(
  page: Page,
  title: string,
): Promise<void> {
  const heading = page
    .getByRole("region", { name: "Output" })
    .getByRole("heading", { level: 2, name: title });
  const backBtn = deliverPage(page).locator(".dv-back-btn");
  if ((await backBtn.isVisible()) && (await heading.isVisible())) {
    return;
  }
  for (let i = 0; i < 3 && (await backBtn.isVisible()); i += 1) {
    await backBtn.click();
  }
  const row = deliverRow(page, title);
  await row.click();
  await expect(heading).toBeVisible();
}

export async function showReadiness(page: Page): Promise<void> {
  const toggle = deliverPage(page).locator(".dv-readiness-toggle");
  if ((await toggle.count()) === 0) return;
  if ((await toggle.getAttribute("aria-expanded")) !== "true") {
    await toggle.click();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
  }
}

export async function expandEpisodeRow(
  page: Page,
  title: "Transcript" | "Editable DAW session",
): Promise<void> {
  await openDeliverOutput(page, "Episode file");
  const toggle = page
    .getByRole("region", { name: "Output" })
    .locator("button[aria-expanded]")
    .filter({ hasText: title })
    .first();
  if ((await toggle.getAttribute("aria-expanded")) !== "true")
    await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
}

export function deliverBench(page: Page): Locator {
  return page.locator(
    ".dv-bench, .dv-page--sub, .dv-page:not(.dv-page--landing)",
  );
}

export async function startExport(page: Page): Promise<void> {
  await goToStage(page, "deliver");
  await openDeliverOutput(page, "Episode file");
  await page.getByRole("button", { name: "Export", exact: true }).click();
}

/** Rows with no menu item; the palette runs them. */
const PALETTE_ONLY_ITEMS = new Set(["Report a problem…"]);

/**
 * Open the Project menu and choose the entry named `item`. A name the old
 * transport Menu carried (Share…) goes to where it
 * lives now, so the specs that still say it keep working until they are
 * rewritten.
 */
export async function openProjectMenuItem(
  page: Page,
  item: string,
): Promise<void> {
  const moved = MOVED_MENU_ITEMS[item];
  if (moved) {
    await openProjectDialog(page, moved);
    return;
  }
  if (PALETTE_ONLY_ITEMS.has(item)) {
    await openProjectDialog(page, "palette");
    const search = page.getByRole("combobox", { name: "Search commands" });
    await search.fill(item);
    await search.press("Enter");
    return;
  }
  const menu = await openProjectMenu(page);
  // The Project menu names its rows without the trailing ellipsis.
  const name = item.replace(/…$/, "");
  await menu.getByRole("menuitem", { name, exact: true }).click();
}

/**
 * Open `dialog` from its entry point: Share (the Invite sheet) from the header's Invite, the Record stage, the palette on the header's search.
 */
export async function openProjectDialog(
  page: Page,
  dialog: ProjectDialog,
): Promise<void> {
  switch (dialog) {
    case "share": {
      const invite = page
        .locator(".stage-frame-header")
        .getByRole("button", { name: "Invite", exact: true });
      if (await invite.isVisible()) {
        await invite.click();
        return;
      }
      const menu = await openProjectMenu(page);
      await menu.getByRole("menuitem", { name: "Invite", exact: true }).click();
      return;
    }
    case "record":
      await goToStage(page, "record");
      return;
    case "palette": {
      const search = page.getByRole("button", {
        name: "Commands and shortcuts",
        exact: true,
      });
      // A resize reaches the header a render later: give the direct button a
      // moment to settle before reading it as absent.
      const direct = await search
        .waitFor({ state: "visible", timeout: 3_000 })
        .then(
          () => true,
          () => false,
        );
      if (direct) {
        await search.click({ timeout: 10_000 });
        return;
      }
      if (!(await projectMenuButton(page).isVisible())) {
        const more = await openHeaderMore(page);
        await more
          .getByRole("menuitem", {
            name: "Commands and shortcuts",
            exact: true,
          })
          .click({ timeout: 10_000 });
        return;
      }
      // A folded or narrow header gives its right side to the Project menu.
      const menu = await openProjectMenu(page);
      await menu
        .getByRole("menuitem", { name: "Commands and shortcuts", exact: true })
        .click();
      return;
    }
  }
}

/** Open the palette as a touch user does: a finger has touched the page, so the Gestures rows show. */
export async function openPaletteAsTouch(page: Page): Promise<void> {
  await page.evaluate(() =>
    window.dispatchEvent(
      new PointerEvent("pointerdown", { pointerType: "touch" }),
    ),
  );
  await page.keyboard.press("?");
}

/** Open the Record stage and return its root. */
export async function openRecordRoom(page: Page): Promise<Locator> {
  await openProjectDialog(page, "record");
  const room = page.locator(".stage-host--record");
  await expect(room).toBeVisible();
  return room;
}

/** Open the Edit corner's eye popover (view options) and return it. */
export async function openViewPopover(page: Page): Promise<Locator> {
  // The eye sits on the Timeline surface; the phone shows one surface at a time.
  await phone.showTimeline(page);
  const popover = page.getByRole("dialog", { name: "View options" });
  if (await popover.isVisible()) return popover;
  // A folded frame moves the corner (zoom, the eye) into the Tools sheet.
  await openToolsIfFolded(page);
  await page.getByRole("button", { name: "View options" }).click();
  await expect(popover).toBeVisible();
  return popover;
}

/** Escape closes the popover alone; the Tools sheet it was opened from stays, so close that too. */
export async function closeViewPopover(
  page: Page,
  popover: Locator,
): Promise<void> {
  await page.keyboard.press("Escape");
  await expect(popover).toBeHidden();
  await closeTools(page);
}

/** Step the track height once, by Alt+= or Alt+- (the eye popover has no height control). */
export async function stepTrackHeight(
  page: Page,
  direction: "increase" | "decrease",
): Promise<void> {
  await goToStage(page, "edit");
  await page.keyboard.press(direction === "increase" ? "Alt+=" : "Alt+-");
}

/** Show or hide a timeline layer ("Volume envelope", "Silence shading"…) in the eye popover. */
export async function setLayer(
  page: Page,
  label: string,
  on: boolean,
): Promise<void> {
  const popover = await openViewPopover(page);
  const chip = popover.getByRole("button", { name: label, exact: true });
  if ((await chip.getAttribute("aria-pressed")) !== String(on)) {
    await chip.click();
  }
  await expect(chip).toHaveAttribute("aria-pressed", String(on));
  await closeViewPopover(page, popover);
}

/** Alt-click `target` (a lane, a clip) at `position` in its own box. */
export async function altClickSplit(
  page: Page,
  target: Locator,
  position?: { x: number; y: number },
): Promise<void> {
  await goToStage(page, "edit");
  await target.click({ modifiers: ["Alt"], position });
}

/** Add a track from the Edit stage's + menu. */
export async function addTrack(page: Page): Promise<void> {
  await goToStage(page, "edit");
  await page.getByRole("button", { name: "+", exact: true }).click();
  await page.getByRole("menuitem", { name: /^New track/ }).click();
}

export async function runPaletteCommand(
  page: Page,
  label: string,
): Promise<void> {
  await openProjectDialog(page, "palette");
  const search = page.getByRole("combobox", { name: "Search commands" });
  await search.fill(label);
  await search.press("Enter");
  await expect(
    page.getByRole("dialog", { name: "Commands and shortcuts" }),
  ).toBeHidden();
}

/**
 * Arm range selection. A touch screen has the bracket toggle in the timeline
 * corner; a mouse drags a range directly, so the same command `range.arm`
 * runs from the palette there. The Range fields fill in once a range exists.
 */
export async function armRange(page: Page): Promise<void> {
  await goToStage(page, "edit");
  // Folded, the toggle lives in the Tools sheet.
  const folded = await openToolsIfFolded(page);
  const toggle = page
    .getByRole("group", { name: "Timeline view" })
    .getByRole("button", { name: "Select range", exact: true });
  if (await toggle.isVisible()) {
    // A mouse move would flip the pointer to fine and unmount the touch toggle.
    await toggle.tap();
  } else {
    if (folded) await closeTools(page);
    await runPaletteCommand(page, "Select a range");
  }
  await expect(page.locator("[data-range-armed]").first()).toBeAttached();
}

/** Disarm range selection the way armRange armed it: the same toggle or palette command. */
export async function disarmRange(page: Page): Promise<void> {
  const folded = await openToolsIfFolded(page);
  const toggle = page
    .getByRole("group", { name: "Timeline view" })
    .getByRole("button", { name: "Select range", exact: true });
  if (await toggle.isVisible()) {
    await toggle.tap();
    if (folded) await closeTools(page);
  } else {
    if (folded) await closeTools(page);
    await runPaletteCommand(page, "Select a range");
  }
  await expect(page.locator("[data-range-armed]")).toHaveCount(0);
}

/** Type a value into a Scrub field: Enter opens its text input, Enter commits. */
export async function setScrub(
  page: Page,
  field: Locator,
  value: string,
): Promise<void> {
  await field.focus();
  await field.press("Enter");
  await page.keyboard.press("ControlOrMeta+A");
  await page.keyboard.type(value);
  await page.keyboard.press("Enter");
}

/**
 * Arm, drag a short range across the reference lane, then set its exact In
 * and Out (seconds) in the Range fields. The edge that is free to move goes
 * first, since a field refuses to cross the other.
 */
export async function selectRangeSec(
  page: Page,
  from: string,
  to: string,
): Promise<Locator> {
  await armRange(page);
  const lane = page.locator('.lane-row[data-track-id="reference"]').first();
  const box = await lane.boundingBox();
  if (!box) throw new Error("reference lane has no box");
  const y = box.y + box.height / 2;
  await page.mouse.move(box.x + box.width * 0.3, y);
  await page.mouse.down();
  await page.mouse.move(box.x + box.width * 0.5, y, { steps: 6 });
  await page.mouse.up();
  const fields = page.getByRole("region", { name: "Range fields" });
  if (!(await fields.isVisible())) await inspectSelectionByKey(page);
  await expect(fields).toBeVisible();
  const out = fields.getByRole("spinbutton", { name: "Out", exact: true });
  const inn = fields.getByRole("spinbutton", { name: "In", exact: true });
  const dragOut = Number(await out.getAttribute("aria-valuenow"));
  // Each field refuses to cross the other, so move whichever edge is free first.
  if (Number(from) < dragOut) {
    await setScrub(page, inn, from);
    await setScrub(page, out, to);
  } else {
    await setScrub(page, out, to);
    await setScrub(page, inn, from);
  }
  return fields;
}

/** Pick how the Player plays: the hear menu next to A/B. It closes on a pick. */
export async function setAudition(page: Page, mode: Audition): Promise<void> {
  const menuButton = page.getByRole("button", { name: "Hear options" });
  const row = page.getByRole("menuitemradio", { name: AUDITION_LABEL[mode] });
  await menuButton.click();
  await row.click();
  await expect(row).toBeHidden();
  await menuButton.click();
  await expect(row).toHaveAttribute("aria-checked", "true");
  await page.keyboard.press("Escape");
  await expect(row).toBeHidden();
}

/**
 * On the phone the Player bar hides the skip buttons; the expanded form has
 * them. Open it (a no-op when it is open) and return it.
 */
export async function expandPlayer(page: Page): Promise<Locator> {
  const expanded = page.locator(".sys-player--expanded");
  if (!(await expanded.isVisible())) {
    await page.getByRole("button", { name: /Expand player/ }).click();
  }
  await expect(expanded).toBeVisible();
  return expanded;
}

/** Close the expanded Player back to its bar. */
export async function collapsePlayer(page: Page): Promise<void> {
  const expanded = page.locator(".sys-player--expanded");
  if (await expanded.isVisible()) {
    await expanded.getByRole("button", { name: "Collapse player" }).click();
  }
  await expect(expanded).toBeHidden();
}

export async function inspectSelection(page: Page): Promise<void> {
  const inspect = page
    .getByRole("group", { name: /^(Selection|Edit) actions$/ })
    .getByRole("button", { name: "Inspect", exact: true });
  // The frame can fold or unfold the dock a few frames after the selection
  // lands (WebKit, short landscape), so look again until the click goes through.
  await expect(async () => {
    // In a folded frame a marker's hover tip can hang over the Tools button.
    const tip = page.getByRole("tooltip");
    if (await tip.isVisible()) await page.keyboard.press("Escape");
    const folded = await openToolsIfFolded(page, inspect);
    try {
      await inspect.click({ timeout: 2000 });
    } catch (error) {
      await closeTools(page);
      throw error;
    }
    if (folded)
      await expect(page.getByRole("dialog", { name: "Tools" })).toBeHidden();
  }).toPass({ timeout: 20_000 });
}

/** Open the Inspector for the held selection unless it is already open. */
export async function ensureInspected(page: Page): Promise<void> {
  const open = page.locator(".sys-inspector, .bottom-sheet");
  if ((await open.count()) > 0) return;
  await inspectSelection(page);
}

/** Inspect by its key, for a selection whose bar a pending card covers. */
export async function inspectSelectionByKey(page: Page): Promise<void> {
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement)
      document.activeElement.blur();
  });
  await page.keyboard.press("i");
}

/**
 * Select the queue row for the comment whose text is `body` and return the
 * Decision card that shows its thread. A phone keeps the queue in a sheet.
 * A guest's link has no Stage bar, so it is already on Review.
 */
export async function selectCommentCard(
  page: Page,
  body: string,
): Promise<Locator> {
  const row = page
    .locator('.sys-queue-row[data-kind="comment"]')
    .filter({ hasText: body });
  if ((await isPhoneShell(page)) && !(await row.isVisible())) {
    await page.getByRole("button", { name: / of \d+$/ }).click();
  }
  await row.getByRole("button").click();
  const card = page.locator("article.sys-decision");
  await expect(card.locator(".sys-comment-body").first()).toHaveText(body);
  return card;
}

/** `selectCommentCard` for the host, who goes to Review first. */
export async function openCommentCard(
  page: Page,
  body: string,
): Promise<Locator> {
  await openPanel(page, "comments");
  return selectCommentCard(page, body);
}

# Web UI

`app/` is the Vite + React 19 (strict TypeScript) frontend for AutoGenBook,
served by nginx in the Docker Compose stack and talking to `api/` over
`/api/v1`. This doc covers the screens, who owns which piece of state, and
how the SSE/run-streaming path works; see `app/README.md` for setup,
scripts, folder layout, the API client layer, and testing (including the
Playwright e2e/a11y suite).

## Screens

Every screen lives under `/app` (issue #355; `src/lib/app-base.ts` is the one place that names it:
Vite's `base` and the router's `basepath` are made from it), so `/app/login`, `/app/p/<id>`; the
routes below are written as the router names them, without the prefix. `/` is the landing page:
static files outside the app (`app/landing/`, built by `scripts/build-landing.mjs`; English and
Czech, the request form; see **The landing page** in `docs/OPERATIONS.md`). The product's name is
written once, in `src/lib/app-name.ts` (page title, hub, landing page). nginx redirects every address the app had before (`/login`, `/join`, `/accounts`,
`/p/...`) to the same path and query under `/app`; the browser keeps the fragment, so a one-time
link handed out as `<origin>/join#<token>` still opens. Links the app builds for someone else go
through `lib/app-path.ts` (`appUrl`); the 401 handler names the current screen with `routerPath()`.

| Route | Component | What it does |
| --- | --- | --- |
| `/login` | `routes/login.tsx` | Email/password sign-in; redirects to `/` (or `?redirect=`) on success. |
| `/` | `routes/index.tsx` → `features/projects` | Projects hub: list (found by the header's search), create/duplicate/delete a project. |
| `/p/$projectId` | `routes/p.$projectId.index.tsx` | The studio: outline pane (left), editor pane (center), the margin workspace (right: comments, review issues and the copilot's suggestions). Dialogs for sources, export, settings, and starting a run are mounted here, each gated by `useUiStore`'s `activeModal`. |
| `/p/$projectId/runs/$runId` | `routes/p.$projectId.runs.$runId.tsx` → `features/runs` | Run detail: live status, event log, artifacts, cost summary. Header actions include Cancel (while active), Regenerate again (for a `regenerate_section` run), and Resume (issue #124 — only when `run.retryable`; the only place this action appears). |

**The studio's columns and the formatting toolbar (issue #487).** The three columns' header rows
line up: the outline's, the editor's (lock, Write/Source, Chapter options, ...) and the margin's. A
closed side pane leaves a slim rail at its edge (`studio-layout.tsx`, `PaneRail`) with the button
that opens it again, level with those rows; the centre column has no band of its own above what it
shows (it used to keep an `h-11` strip for those two buttons, empty whenever both panes were open).
Each side pane has exactly one header row (issue #504): its own controls and, at the far right
after a thin separator, its close button. The outline's row holds its title, its actions and "Hide
outline pane", fitted to the row's width (a container query on the row's content box): the title
from 25rem, the actions 32 px from 21rem, 28 px from 18rem, 24 px below, and below 16rem "Expand
all" / "Collapse all" give way (the rows' chevrons and the arrow keys still do it). The right column's row is the column's
(`right-pane.tsx`): the open section's margin puts its card filter and actions at its start through
a second portal (`MarginHeaderHostContext`), and "Close right pane" stays at the end whatever the
column shows (an empty one, a glossary in the centre). The card filter keeps its order - All,
Comments, Suggestions, Review - and shows icons with their names in tooltips where the row is
narrower than 380 px (the column at its default width and less, the narrow-screen sheet), its names
wider; the selected option's look keys on `aria-checked` (`toggle-group.tsx`), since a tooltip
trigger takes over an item's `data-state`. Closing a pane moves the focus to its rail's button.
Under the editor's header, directly above the text, is the **formatting toolbar**
(`features/editor/format/`), the same in the Write and the Source view: Bold, Italic | Heading (a
menu: Paragraph and the headings the section can have - its body's heading 1 is the level below the
section's own, capped at 6, as `engine/assemble/markdown.py` `normalize_body` re-levels them; a
section at the bottom has none), Bullet list, Numbered list, Quote | Insert citation, Inline
formula, Display formula, Table, Link, Inline code | Undo, Redo. The order is the order of what a
course text needs most, and also the order in which controls give way to a "More formatting" menu
when the row is narrow (from the end; `format-layout.ts` `visibleCount`, from the row's width and
fixed control sizes): nothing wraps, nothing moves into the header. Strikethrough (rare in a course
text) and footnotes are not offered: a section's `[^1]` would collide with another section's in the
assembled book, and pandoc's inline `^[...]` is not Markdown the editor reads.

- *One command, three ways in.* Each control runs the open view's own command (`FormatTarget`):
  in Write the ProseMirror command its key runs (`wysiwyg/plugins.ts`, `formatting.ts`, and
  `wysiwyg/write-format.ts` for formulas and tables), in Source the CodeMirror command in
  `format/source-format.ts`, which the Source view's keys now run too (`format/source-bridge.ts`;
  `BINDINGS` lists the formatting keys under `where: ['write', 'source']`); the command palette
  lists the same commands (`format-commands.ts`, with their keys) and runs them in either view.
  The tooltip names the command and its key as the platform writes it; `aria-keyshortcuts` carries
  every key.
- *Toggles.* A mark, list, quote, heading or formula control is pressed (`aria-pressed`) while the
  selection is in that formatting, and pressing it again takes it off. In Source a control wraps or
  unwraps the Markdown markers by the editor's own Markdown parse (bold, italic, code, link) or by
  lines (headings, lists, quotes: every line the selection touches, numbered from 1; blank lines in a
  quote get `>` so it stays one quote); with nothing selected the markers go in with the caret between
  them (`****`, `$$`, `[](address)`). As in Write, a heading never goes into a list or quote and no
  list or quote wraps a heading; nothing formats inside code.
- *Formulas and tables.* In Write these are atoms edited in Source: the selected text becomes an
  inline formula (a selection in a paragraph made a display formula splits the paragraph around
  it), a selected formula becomes text again, and with nothing to take a placeholder goes in and the
  Source view opens with it selected, ready to type over (the table: its first header cell). In
  Source a display formula puts `$$` fences on lines of their own; a table goes after the paragraph.
- *Link and citation* ask first: the Write view's own link form and citation picker, opened by the
  selection in either view. The link form opens on the link around the caret to change its address
  (empty: remove the link), or links the selection; with nothing selected the address goes in as
  the link's text. In Source an address with a space or a parenthesis is written in angle brackets.
  The citation goes after the selection with a space where the engine needs one.
- *Atoms stay whole*: in Source no command formats inside what the Write view shows as an atom -
  code, a formula (display or inline), a table row, a rule; marks go after a line's prefix (`#`,
  `>`, a list marker), never around it; a second press takes the marks off every line again, and
  with nothing selected takes an empty pair out. In a LaTeX section the keys stay CodeMirror's.
- *Disabled, never hidden*: while a run writes the section, for a role that may not edit, for a
  LaTeX section, in a Write view that is not editable (a chapter with sections) or while the editor
  loads, every control; a control that does nothing where the caret is (a heading in a list, undo
  with nothing to undo, a citation without sources) on its own. A disabled control is
  `aria-disabled` and stays focusable; its tooltip gives the reason on hover and on keyboard focus,
  and a click, a tap or Enter on it opens that tooltip for four seconds - the way a finger, which
  never hovers, gets it (the #478 touch audit's finding). In the "More" menu a disabled entry shows
  its reason under its name. A content lock does not disable formatting: it keeps a section out of a
  run's rewrite, and the section stays editable.
- *Keyboard and touch*: `role="toolbar"` (Radix Toolbar): one tab stop, arrow keys, Home and End. A
  pointer press keeps the text's focus and selection. Where a finger may be the input
  (`any-pointer-coarse`) controls are 40 px and the row 48 px, and fewer fit before "More".
- *Bundle*: the toolbar and the Source commands load with the section's editor chunk
  (`manuscript-sheet`), the Write commands with the Write editor's chunk; nothing loads eagerly.

**Project settings: Extended reviews (issue #249).** The header's Settings action opens
`features/projects/components/project-settings-dialog.tsx` (the project's metadata and generation
bounds). Its one switch, "Extended reviews" (`project.extendedReviews`), has an info icon whose
tooltip says what it does and what it costs (`EXTENDED_REVIEWS_HINT` in `lib/labels.ts`): on, a
section gets a second revision round whenever a major issue is still open after the first; off (the
default), only a critical issue or a major grounding/citation issue earns one. Runs queued after
the change use it.

**Sources dialog and bibliographic records (issue #175).** The header's Sources
action opens `features/sources/components/sources-dialog.tsx`: a rail (upload,
then Type / Status / Record filters with counts) and a table of the project's
sources. Each row carries two state icons, each with an accessible name and a
tooltip, coloured with the theme's `*-text` tokens (`lib/source-status.ts`):

- *Status* - the knowledge-base state: indexed (green check, chunk count in the
  tooltip), processing (amber spinner, an upload-time job other than the record
  lookup is queued or running), indexed on the next run (amber ring, `status:
  ready`), not indexed (red).
- *Reference* - the record's state in front of a one-line summary ("Lamport et
  al. (1982)", the full record in the tooltip): verified (green, from a DOI/ISBN/
  arXiv lookup), confirmed (green, entered or confirmed by a user), to confirm
  (amber, a title-search or LLM suggestion), no record (amber; the job's `note`
  in the tooltip when the services did not answer), no record from a scan
  (amber scan icon, issue #401: the job's `reason` is `scan`, `ocr_failed` or
  `ocr_language`, its `note` in the tooltip), looking up (spinner, a
  `bibliography` job is queued or running), lookup failed (red, the job's error
  in the tooltip). The Record filter "Needs attention" keeps the
  amber/red ones.

Clicking the reference cell (or the row menu's "Bibliographic record") opens
`source-record-dialog.tsx`, loaded lazily: one quick-fill box that recognises a
pasted DOI, ISBN (checksum), arXiv id or BibTeX entry (`lib/identifier.ts`) and
fills the form from `POST .../bibliography/lookup` (its 404/422/503 shown
inline), and the CSL-JSON form (`lib/record-draft.ts`) - type, title, year,
authors as person (family/given) or organisation (literal) rows, and the
variables the type usually carries (journal/volume/issue/pages, publisher/place/
ISBN, website/URL/accessed, ...; any other variable with a value shows too, and
variables the form does not show are kept). Type and title are required, as in
the API. A `suggested` record shows as the form with **Confirm** (`POST
.../bibliography/confirm`) until it is edited, then **Save** (`PATCH bibRecord`,
which makes it `manual`); the footer's re-lookup icon re-queues the
`bibliography` job (hidden for `manual` records, which no job overwrites). The
dialog follows the live source, so a lookup that finishes while it is open
replaces an untouched form.

**Reference library (issue #375).** The rail's **Import library** (owner, editor) opens a dialog
(`import-library-dialog.tsx`): choose a `.bib`, `.json` or `.ris` export; the server reads it and
the dialog lists each entry (title, authors, year), a check icon for a sure match or a question
mark for a doubtful one (what matched in its tooltip), the record state of the source and a source
picker with "No file yet" first. Ticked on opening (`lib/library-import.ts`): a sure match that
fills a missing or unconfirmed record, and an entry no source is that is not listed yet; a
doubtful match, or one that would replace a verified or confirmed record, waits for the author; a
record identical to the source's cannot be ticked; two ticked entries on one source block the
import. **Import N** sends the same file with the decisions. Entries without a file appear
under the rail's **No file yet** filter (with their count; only when there are any) as a list
with an attach icon (upload a file: it becomes a source with the entry's record) and a remove
icon.

While the Sources table is open and any source has
a queued or running job, it refetches the list (`useSourceJobsPolling`, the
table's own `refetchInterval`): every 2 s while jobs move, backing off to 30 s
while none changes its status or `updatedAt`, and stopping after 5 minutes
without a change or once none is active. The list's other readers (the editor,
the outline's scope picker) never poll. A save the API rejects with a 422 about
a text or name bound marks that field and moves focus to it; the form also
checks those bounds itself (`MAX_CSL_TEXT_CHARS`, `MAX_CSL_NAMES`).

**Account dialog (per-user LLM key).** The account menu (`components/layout/account-menu.tsx`,
the same in the hub's header and the studio's) has an “Account settings” item opening `features/account/components/account-dialog.tsx`:
a status line (“No key set” / “Key set, ends in ••••1234, updated <date>”), a
password-type input to set or replace the key, Save and Remove. When
`GET /auth/me` reports `llmKeyConfigurable: false` the dialog explains why and
disables the input. The start-run dialog reads the same `auth.me()` data: under
policy `required` with no key it shows an alert (with a shortcut to the account
dialog) and disables the Start buttons; under `optional` it says nothing (the
shared key is used). The key is only ever held in the input until
submitted - the API never returns it.

Under `required` without a key (issue #481) every other action that would call a model answers
`409 llm_key_required`, and the app says it once where the person acted, with an **Account
settings** action: a toast (`features/account/lib/llm-key-error.ts:handleLlmKeyRequired` - outline
proposal, export, retry, citation check, chapter summaries, text alternatives, copilot chips and
proofreads), inline in the prompt window and on a suggestion card whose Ask again was refused. A
failed run whose message names the account settings (refused at claim, or the gateway rejected
the starter's own key) gets the same action on its toast, and a suggestion that failed with
`llm_auth` leads with **Account settings** for its author. Skipped background work shows on the
source: a record left `missing` with job reason `no_llm_key` reads `nokey` (a key icon, "No record:
no usable LLM API key to read the file with"), and the figures chip of a source whose figures were
not described turns its icon amber and carries the note in its name. In the palette's search mode, when the
search answered `index.state: unavailable` and the user has no key under `required`, a footer
button "Search by meaning needs your LLM API key" opens the account dialog.

**Outline composer and drafts (issue #185).** A project needs only a title and a topic (the New
project dialog); authors default to the creator and the output language to the creator's last
project's, else the language the title and topic are written in - shown and changed from the
language chip next to the project title (`features/projects/components/language-menu.tsx`) and in
Settings. An empty project opens on the composer (`features/outline/components/outline-composer.tsx`)
in the centre pane: type or paste an outline, or import a DOCX, PDF, PPTX, Markdown, text or JSON
file (button or drop). The engine parses it as it changes (`POST .../outline/parse`, debounced,
`hooks/use-outline-import.ts`) and the outline pane shows the result as a draft
(`outline-draft-tree.tsx`): new rows +, renamed or moved ones ~, removed ones −, with page budgets
where the input stated them. With an outline already there, the toolbar's Import opens the same
composer and the draft is a diff: removed sections stay when merging (the default whenever one of
them holds text) and go when replacing; every added or removed row can be flipped. Apply sends the
draft as one `PUT /outline` with the parse's `ETag` as `If-Match` (a draft made against an older
outline is re-parsed instead of applied) and is undoable with Ctrl+Z like any structural edit.
Matched nodes keep their content and comments. Draft state lives in
`stores/outline-draft-store.ts`; the pure diff helpers in `features/outline/draft.ts`.

**Outline proposals (issue #185).** The composer's sparkles button asks the engine for an outline
(`POST .../outline/proposals`, a `plan` run): chapters planned from the topic, whatever the composer
holds (a draft or a syllabus to build on) and each source's own headings, then each chapter's
sections from passages retrieved for it. **Propose sections** in a row's menu (its "More" button or
context menu) asks for that one node's sections. The proposal streams into the same draft view an
import uses (`hooks/use-outline-proposal.ts` reads `GET .../outline/proposals/{runId}` every 1.5 s):
chapters first, filling in with sections; the button becomes Stop while it runs, Discard cancels
it, and Apply works as for an import. Proposals are `plan` runs, which `useProjectRuns` leaves out:
they neither lock the outline nor show as the project's run. A reload (or another tab) restores the
project's latest proposal from the server (`restoreProposal`): a running one is followed again, a
finished one opens for review unless this browser applied, discarded or replaced it (the last
settled proposal per project is kept in `localStorage`) or the outline already says what it proposes.
A chapter row's status badge rolls its sections' statuses up (`model.ts:rolledUpStatus`).

**Outline tree editor (issue #185).** The outline pane (`features/outline/components/outline-pane.tsx`,
`outline-row.tsx`) is keyboard-first. With a row focused: arrows move the selection and
expand/collapse (the ARIA tree pattern), Home/End jump, Enter or F2 renames, Alt+Enter opens the
section's brief, Alt+↑/↓ move the row
among its siblings, Alt+→/← indent/outdent it, Delete removes it (no confirmation: the toast's Undo - while the
delete is still the latest edit - and Ctrl+Z bring it back), Ctrl+Z / Ctrl+Shift+Z (or Ctrl+Y) undo and redo. While renaming, Enter saves and
opens a new sibling below (an empty new row disappears on Enter or Escape), Tab / Shift+Tab indent /
outdent the row, Backspace in an emptied title removes the row if it has no sub-sections and no
text; Tab never leaves a focused row trapped (it
indents only while renaming). Rows are dragged by a **handle** left of their icon
(issue #294): the row's full height and 24 px wide in both densities (it was 20 px dense, under
WCAG 2.5.8's 24 px; #310), shown on hover and on the
selected row, the only drag source - so clicks, double-click rename and the page budget never start
a drag - with the whole row as the drag image and the dragged row dimmed in place. Over a row, its
upper half drops before it and its lower half after it, or - with the pointer right of the
target's icon, as in file trees - inside it as its last sub-section; just below an open section it
becomes its first sub-section, and the empty space below the last row takes it as the last chapter
(`drop-zone.ts`; a drop on its own place sends nothing). An insertion line at the depth the row
lands at marks before/after/first; a tinted, ringed row marks inside; a target the move cannot go to (depth limit, its own subtree, a run)
shows the not-allowed cursor and no mark. Resting on a collapsed section it can go into for 0.6 s opens it, the dragged row hides its
actions and dims with its sub-sections, and
the pane scrolls near its top and bottom edges. HTML5 drag and drop does not work on touch
screens; there, and from the keyboard, Alt+arrows move rows. The outline has two **densities**, a
per-browser view preference (`ui-store` `outlineDensity`, toggled by the "Dense rows" button in the
pane's status bar or the exported `toggleOutlineDensity`). **Normal** (the default, issue #310) rows
are two lines, 56 px: the number and title have the first line to themselves, and the second holds
the status, the badges, the three actions in a place of their own (shown on hover, so the status
never swaps out) and the page budget. **Dense** rows are today's single 28 px line whose right-hand
slot swaps the status for the actions on hover. A finger cannot hover: where one may be the input
(`any-pointer-coarse`: a touch screen, a tablet with a trackpad, a touchscreen laptop) the selected
row - the one tapped - shows its actions, as it shows its drag handle (#476). Both have 24 px actions and drag handle (a chevron's
24 px box extends to the right, never under the handle); what yields when narrow and the drop zones
follow the row size. A new row
opens only on an explicit action (the toolbar "+" for a chapter, a row's "+" for a sub-section, Enter
after a rename for a sibling), numbered where it lands, with a "New chapter" / "New sub-section"
placeholder; it is only created on the server once it has a title. A dense row's right end is one slot
with two faces, never both (issue #285, after #258): at rest its **status** (and the generating
spinner), on hover its three **actions** (a normal row shows both, side by side) - "+" (add a sub-section; always shown,
disabled with the reason in its title at the project's outline depth, during a run or under a
content-locked section), **Brief**, and **More**, a menu with the same entries as the row's context
menu (Propose sections, Rename, Edit brief, Lock/Unlock content, moves, Delete; Shift+F10 or the
menu key open it on a focused row, which keeps showing its status). The dense slot has a fixed width, so
nothing moves when the faces swap and the page budgets line up.

**The review in the outline (issue #310).** No item of its own on the row: the status badge speaks
for the review. A section with open review issues (`openMajorIssueCount` / `openMinorIssueCount`,
the open `kind=review` cards) shows "2 major" (destructive tint, the margin cards' triangle) or, with
no major open, "3 minor" (warning tint, circle) in place of its status; with nothing open its status
stays ("Review ready"). A chapter shows the worst of the tree below it, summed
(`model.ts:rolledUpIssues`). Word and shape, never colour alone: the badge's accessible text is the
full count ("2 major and 1 minor review issues open"), and where the line is too short for the badge
the severity's icon stands in for the dot, with the same name (`components/row-status.tsx`). Beside
the filter field a pill with the book's two totals (shown while anything is open) toggles **only
the sections with open issues** and the chapters above them; like the text filter it opens every
branch and disables moves, and the arrow keys walk only the rows shown (with either filter). It
turns itself off when nothing is left open. Dismissing a review card moves the counts at once.

**The review overview (issue #310).** The grid button beside the filter pill, or *Review overview*
in the palette, opens one dialog (`features/review/components/review-overview-dialog.tsx`, modal
`review` in the `ui-store`) for the whole book: how many sections were reviewed (of all leaves),
the open issues by severity, **Citations** (issue #386, A3b: the book's citations by the status their
chips show - the four status icons with their counts, and the open unsupported claims; each count's
tooltip and accessible name give its measured reliability from `docs/ENGINE_REWRITE.md` A.9, such as
"Auto-check passed: 9 in 10 supported on the labelled set" ("no measured figure" for a citation not
auto-checked), and nothing says a person verified anything; hidden while every count is 0; the
counts refetch when a section's text is saved or restored and when a run updates the book), the open issues by type (from `GET .../review`'s `types`, each with its
major and minor counts beside the bar), and one **tree table** - chapters > sections > sub-sections
to the project's depth, a real `<table>` whose parent rows hold an `aria-expanded` button naming
the section, columns Section, Pages, Major, Minor and First open issue (the section's first open
issue from `GET .../review`, majors first). Parents sum their sections
(`features/review/overview-model.ts`). **Open issues** (the default while anything is open) hides
the clean branches, **All** shows every section; one button expands or collapses every chapter. A
section's title closes the dialog and opens it in the editor (`?node=`). The overview refetches
with the review cards (`projectKeys.review`, invalidated by every comment write). Where the reviews carry the
revision's numbers (`reviewSummary.fixedIssues` / `raisedIssues`, issue #310 phase D) a **Fixed by
revision** card (n of m raised) and a **Fixed** column show what the revision rounds fixed; sections
reviewed before the engine kept its rounds show "–" and count in neither.

**What the review changed (issues #310, #321).** For a section the review loop revised
(`reviewSummary.revisionRounds > 0`) a dialog over the studio shows what the revision did
(`features/review/components/revision-changes.tsx`, loaded lazily with its first opening, never a
view of the editor: its Write/Source switch and state are untouched). Three ways in: the file-diff
icon button in the section's review strip, the section's number in the review overview's **Fixed**
column (the overview closes and the section opens with the dialog over it: one navigation with
`?node=...&review=changes`, the request dropped from the URL once the section has it, so a section
with unsaved edits that blocks leaving blocks both), and the palette's *What the review changed*
for the open section (disabled, with the reason, for a section without rounds). The title names the
section. It shows a round's text before the revision against the revised text from
`GET .../review-rounds`, word by word from the API's hunks (no diff library in the app): removed
words struck through (`<del>`), added ones underlined (`<ins>`), both with a hidden
"Removed:"/"Added:" for screen readers, and each issue's number where the revision addressed it
(after the edit that touches its quote, else at the end of the quote) as a button to the issue
beside the text. Both directions: a number in the text gives the focus to its issue, and an issue
with a place in the text (the card by pointer, its description button by keyboard) scrolls its
change into view - the edits inside its quote, or the quote itself where the revision did not touch
it (`changePieces` gives each run of text the issues whose change it is) - and marks it with an
outline (and a bar beside the issue), not colour alone, giving the focus to the issue's number
there (so a screen reader lands at the change; the number leads back); the scroll is instant under
`prefers-reduced-motion`. Whole-section issues have no place in the text and offer no jump. Beside
the text: the round's numbers (raised -> fixed, open; words added and removed), then each issue the
round answered, **Fixed** or **Still open** as the verifier found it (an issue it gave no verdict on
stays open), or **Citation removed** (a broken-link icon, issue #363: the round dropped a citation the
citation check found unsupported and kept the sentence, which is now an open "Unsupported claim" card,
counted as open), **Re-cited** (a book-with-check icon, A2b, only with the engine's opt-in
`AUTOGENBOOK_CITATION_REPAIR`: before the reviser the engine found another
excerpt of the project's sources that the check finds states the sentence, and cites it instead; the words
are unchanged) or **Rewritten to the source** (a pen icon: the sentence was rewritten to what its cited
excerpt states, and the check passed the new sentence; only with `AUTOGENBOOK_CITATION_REWRITE` too) - both
resolved, with the engine's note naming
what it did - with the verifier's note; a still-open issue keeps its review card's **Fix with
Copilot** (the dialog closes onto the issue's card in the margin, where the suggestion comes in over
the text) and **Dismiss**. Problems the revision introduced follow. A round the engine undid because
it left the section worse (`kept: false`, issue #319) says so (an undo icon on its round switch and an
"Undone" mark, its tooltip saying the section kept its text from before the round; the counts
above it are the attempt's); its issues keep their cards' actions, fixed in the attempt
or not, since the section's text is the one before it. With two rounds a switch picks
the round. The text and the issues scroll each on their own (side by side when wide, the issues
below the text when narrow). Escape closes it; the focus goes back to the control that opened it
(the sheet remembers it: a Radix dialog only returns focus to its own trigger), or to the text when
it was opened from the overview. The rounds are what the engine's revision produced, never a diff
against today's text: when the section's text differs from the one the run imported with that
review (`reviewSummary.textHash`, sha256 like `contentHash`), the panel says **Edited since this
revision**; the diff itself is unchanged. A section without rounds - never revised, or generated
before the engine kept them - has no strip button and no link in the Fixed column, and the palette
lists the command disabled with the reason. State stays visible at rest: the page budget (editable in place), the content-lock badge,
comment/suggestion counts and the source-scope pill. Each row line is a size container, and what yields is worked out per row from
what it holds (`row-fit.ts`: its section number's length (dense), its badges, the status badge's own
words (normal)): when the width left after
the indent is short the status badge becomes a dot in its colour (named for
assistive tech), then the page budget and the source-scope pill give way, the section number last, and the
title keeps at least a few characters; a narrow pane also indents less per level, so no row
overflows the pane (issue #259). With the project's chapter summaries on (the default, issue #484), a
chapter row that has text, or a digest, carries the digest's icon (none yet, drafted, edited, drafted from an
earlier text) that opens its summary and key terms with a Draft action, and the toolbar a Glossary icon once
some chapter does; an outline without text shows neither. The Run dialog's size line then ends with the same
icon and `+6–10 %` (named for assistive tech: what drafting them adds to a full run). Nothing else appears under a row. The brief (`summary`) is edited in the editor header's
Chapter options: a row's **Brief** action (also *Edit brief* in its context menu, Alt+Enter) selects
the section and opens that popover with the cursor in the brief (`?options=brief`, consumed by the
section like `?copilot=rewrite`). The status bar shows the
top-level page total against the project budget and offers **Fit to budget**
(`POST .../outline/fit-budget`) whenever the budgets do not add up at any level - nothing is
rescaled without that click. A section added one at a time takes what its parent's budget leaves,
or an equal share with its siblings shrinking to make room. The background poll pauses while
writes are queued or a title is being typed (`outline-activity.ts`). Pure planning lives in `features/outline/commands.ts`; the writes in
`hooks/use-outline-editor.ts`: optimistic, sent in order through one queue per project, refetched
once the queue drains. Undo history (`stores/outline-history-store.ts`, this tab only) replays a
field edit as the opposite PATCH and a structural edit (insert, delete, move, fit) as one
`PUT /outline` of the previous structure (ids and titles; budgets too for a fit), which keeps or
revives every node with its content and comments. That `PUT` carries `If-Match` with the version
this tab's last write returned, so an undo after someone else changed the structure is refused
(412, "changed elsewhere") and the history is cleared; a structural undo while a run is active is
refused before it is sent.

**Content locks (issue #113).** In the studio's outline pane a drafted leaf
section can be *content-locked* from its row's menu ("More" or the context menu)
(“Lock content — keep as-is on the next run”) or from the editor header's lock
button (“Lock content: keep as-is on full runs”). A
locked row shows a persistent lock badge, the pane's status bar counts
`N locked`, and an “Unlock all” toolbar action (with a confirm) appears once
anything is locked. The start-run dialog shows “N of M sections are locked.
They will be kept as-is and used as context for the rest.” with an “Unlock all
and regenerate everything” shortcut; a *Rewrite* of a locked node is refused by the
API (its 409 reason is shown in the prompt window; unlock from the header button),
while *Revise* works on a locked node, since the lock only protects the text against
runs; the editor's header lock button shows
as pressed but the section stays editable — what you edit is what the next run keeps
and hands to later sections as context. The rule for *when* a node may be
locked (leaf only, non-blank content) lives in
`src/features/outline/content-lock.ts`, mirroring the API's 409/422 checks;
the API contract is in `docs/WEB_API_REFERENCE.md` (`contentLocked`,
`POST .../outline/unlock-all`). Whether a run may split sections further is a
per-run choice (Start run's subdivision switch); there is no per-node switch.

**Editor header, Chapter options and status bar (issue #182, phase 1).** Once a
section is selected, `features/editor/components/manuscript-sheet.tsx` renders
a header (left to right): the content-lock icon button
(`lock-content-button.tsx`, same enablement rules as the outline row; a button
that cannot act is `aria-disabled`, not `disabled`, so its tooltip stays
reachable), a **Write / Source** toggle group (Source is the CodeMirror
`SectionEditor`; Write is the rendered manuscript view, editable in place since phase 5 (see
*The editable Write view* below), read-only where a section cannot be edited — the
persisted `editor-store` view is `'write' | 'source'`, a stored legacy
`'preview'` migrates to `'write'`), a **Chapter options** chip opening a popover
(`chapter-options-popover.tsx`) with the section's **Brief** (`summary`, what the section must
cover: a text area that grows with it, then scrolls) and its standing generation settings —
equation density, math level, **Writer instructions** (`subPrompt`) — plus the
source scope (`NodeSourcesSection`), saved as you edit (sliders/text debounced,
a pending edit is flushed when the popover closes or the section changes), a
**Copilot** icon button that opens the prompt window at section scope (it is
`aria-disabled`, with its reason in the tooltip, for a container node only; for a
LaTeX-only section it opens the window locked to Rewrite, since the server anchors
and revises Markdown; it is what keyboard focus returns to when the window closes), and, pinned
at the far right, a **More** menu (Copy Markdown, Download section .md, Open in
run) followed by the save status. Below the `xl` breakpoint the Chapter options
and save-status labels collapse to icons. There is no Properties sheet any more:
the outline row's gear button and the context menu's *Properties* item were
removed with it.

The editor's status bar (`editor-status-bar.tsx`) shows `N characters · M words`
of the live draft on the left (characters are Unicode code points), an
**`N sources`** button in the middle and, in the Source view, the caret position
`Ln x, Col y` (column in code points) on the right (in the read-only Write view, which has
no caret of its own; since phase 2 it publishes the Markdown position of the
text selection, so the readout appears there once something is selected). The caret and selection live in
`stores/editor-selection-store.ts` as `{from, to, line, column}` with `from`/`to`
as code-point offsets over the Markdown source, so a caret move re-renders only
the status bar readout. The sources button toggles a non-modal drawer that sits
between the editor and the bar (`sources-drawer.tsx`) listing the section's
effective sources — the resolved scope (own selection, inherited from an
ancestor, or all project sources), each source's chunk count and how many
passages of it the last run cited (`ragCitations` matched on `kbSourceId`; not a live
count), with sources whose indexing failed marked as not searched — and a
*Change scope* link that closes the drawer and opens Chapter options focused on
its Sources section. Escape pressed inside the drawer, or on the sources button,
closes it. What left the status bar compared to before: the `≈ N pages` estimate
and the `N equations` count (dropped), the reviewer score badge (now in the margin's
review summary strip, when a run produced one) and the `Locked` badge (now the pressed state of the
header's lock button). The save status moved to the header.

**Citations in the project's style (issue #176).** The browser runs no citeproc: the sheet reads
`GET /projects/{id}/citations` (style: the project's `citationStyle`, else the API's language
default; `api/queries/citations.ts`, under the project's detail key, `ETag`-revalidated) through
`hooks/use-citation-rendering.ts` and hands it to every chip through `CitationRenderingContext`
(`lib/citation-rendering.ts`). Chips are per *cluster*, as the engine renders them: markers in one
bracket (`[a; b]`) or separated only by spaces on one line (`[a] [b]`) are one cluster
(`citation-keys.ts:mergeAdjacent`, the engine's `merge_adjacent`), keyed by its signature (the keys
`|`-joined) - one chip in the read-only view (`remarkCitations`) and one atom in the editable Write
view (`wysiwyg/parse.ts`). A chip reads as the cluster's rendered text (`[1, 2]`,
`(Vargo & Akaka, 2009, p. 3)`); a cluster the rendering lacks (just typed) reads as its sources'
names and pages until the rendering is asked for again, 1.2 s after the section's saved version
changes. A chip has **one card** (`components/citation-card.tsx`, issue #485), anchored to it: each
cited work's entry in the style and, per key, the check's status (icon and wording), the locator
(in the book language's terms: `s. 5` in Czech, `p. 5` in English) and the excerpt the run read.
It **peeks** when a pointer that hovers (mouse, trackpad, a pen above the screen; not a finger, by
each event's `pointerType`) rests on the chip for 200 ms, when the keyboard focuses it (the
read-only view's chips are buttons; unresolved ones are `aria-disabled` but still focusable) or
when the keyboard moves the Write view's selection onto a citation atom (the atom fires
`citation-select`, `wysiwyg/citation-events.ts`) - not for focus or a selection a tap or a click
brought (`lib/input-modality.ts`, #476). Peeking it is a `role="tooltip"` the chip is
`aria-describedby`, takes no focus and no pointer, clamps each excerpt to three lines, and closes
on any other press, Escape, scroll, or when the pointer, focus or selection leaves. A click, a tap,
Enter or Space on the chip (Space on a selected citation atom) **pins the same card** where it is:
a non-modal Radix Popover (`role="dialog"` named by the citation as it reads, no backdrop) that
takes focus, shows its two icon actions (the sources drawer's bibliography, close) and the whole
excerpts (`whitespace-pre-wrap`; the card scrolls within the viewport when they are long), and the
read-only chip says `aria-expanded`; Escape there goes no further (the margin's side sheet stays). It follows its chip while the text scrolls and closes once the
chip is out of view; Escape and the close button close it and give focus back to the chip or the
editor (no peek follows); a click outside closes it and leaves focus where the click put it; a
click on another chip pins that one. It flips above the chip near the bottom of the window and
stays 8 px inside it at 1000 px. A finger gets no peek: a tap pins the card. It follows a chip a new
rendering replaces. The Write view's citation and figure-reference atoms carry no native `title`
tooltip (it would show beside the card); the others keep "Edit in Source".

**Surfaces over the text (issue #485).** In the Write view and the read-only view at most one
surface is open over one piece of text; opening one closes the others, and Escape closes the
topmost (Radix layers; a peek, being a tooltip, leaves the Escape to what has focus) and gives
focus back to where it was. The selection toolbar, a pinned card
and the Write view's forms say so in `stores/text-surface-store.ts`; peeks read it. **Nothing stays
open after a press or focus outside it** (issue #506): a press (mouse, pen or finger) or focus
anywhere that is neither the text nor what acts on its selection closes each of them - the page
beside the sheet, the editor's header, the outline, the margin, the app's header, and for the
selection toolbar also the window losing focus. What acts on the selection is marked
`data-acts-on-text` (`lib/acts-on-text.ts`): the toolbar itself, the formatting row and its menus,
the link, caption and citation-picker forms. A press is decided when the pointer is let go
(`onPressOutside`): one that turns into a scroll (a finger panning, a scrollbar dragged, overlay
ones too) or that the browser cancels is not a press, nor is a drag that starts in the text and ends
outside it; the window losing focus to a frame inside the page (an extension's bubble) does not
count either. Focus goes back to the text after a form closes only if it has not moved elsewhere
(`backToText`). The selection itself stays as it was (a press outside the editor does not change
ProseMirror's); the toolbar comes back when the person makes or changes a selection in the text, or
presses in the text again (the same words included). The formatting row acts on the selection
and the toolbar stays beside it (Bold on a selected word bolds it at once).

| Trigger | What opens | What closes it |
| --- | --- | --- |
| A pointer resting 200 ms on a citation chip, keyboard focus on it, the keyboard selecting its atom | The citation card, peeking (not while the toolbar, a pinned card or a form shows) | Pointer/focus/selection leaving, any other press, Escape, scroll, the toolbar or a form opening |
| A click, a tap, Enter or Space on a citation chip | The same card, pinned (focus moves into it) | Escape or its close button (focus back), a click outside, the chip leaving the view, its sources button, a click on another chip (which pins that one) |
| A pointer resting on a figure reference, keyboard focus on it | Its picture (Radix HoverCard; not while the toolbar, a pinned card or a form shows) | Pointer/focus leaving, Escape, the toolbar, a pinned card or a form opening; a click jumps to the figure |
| A text range a person selected (mouse or keyboard), a range that holds a citation included; the read-only view too, for whoever may comment | The selection toolbar | The selection collapsing or becoming one atom, Escape (for that selection), a card pinned or a form opening, a press or focus outside the text, the window losing focus |
| A click or the keyboard selecting one atom (a citation, a figure reference, a formula, a figure) | Nothing more: no toolbar (the shortcuts still act on it); a block atom shows its "Edit in Source" hint, which sits in the text, not over it, and only while the editor has focus | Moving the selection; the hint also goes with a press or focus outside the editor |
| Ctrl+K, a figure's caption button, `[@` / Ctrl+Shift+B in the Write view | The link address, caption or citation picker form | Its own Enter/Escape/cancel, a press or focus outside it; while it is open the toolbar and peeks give way |
| A click on a comment or suggestion highlight | Its card in the margin (beside the text, not over it) | - |
| A pointer resting on an icon button (the toolbar's, the card's) | Its tooltip, part of that surface | Pointer leaving |

**The passage and check behind each citation (issue #367).** The sheet reads
`GET .../outline/{nodeId}/citation-evidence` (`citations.evidence`, under the section's outline key,
so a finished run refetches it): per key the excerpt the engine read for it and the citation
check's verdict per citation, each with the sentence it judged, marker included. `lib/citation-
evidence.ts:citationStatuses` matches those sentences against the current text: a citation whose
sentence is still there exactly gets its verdict, any other (added by hand or through the copilot,
edited since, from before the check, a key it cannot judge) is unchecked - so a status never
outlives an edit. Statuses are keyed by where the marker starts (the read-only view's
`data-src-start`, the Write view's `posToSrc` of the atom, a block atom's offset added) and handed
down through `CitationStatusContext` and `AtomHost.setStatuses`. A chip shows its status by icon and
border, never by colour alone, and its colour ranks the statuses as the review cards rank issues
(`citation-chip-classes.ts:CHIP_STATUS`, `STATUS_TONE`): a scan icon (**Auto-check passed**: the
system's check judged the excerpt to state the sentence - on the labelled set 91 % of such pairs
truly are supported, nothing says a person verified it), a circle with one half shaded (**Auto-check
found partial support**, issue #387: the
judge's `partial`, the excerpt states part of the sentence - 30 % of such pairs are truly supported;
on the finished bench books, by two blind labellers, 3 of 8 English (4 not, 1 split) and 0 of 7 Czech amber citations were truly
supported (`docs/ENGINE_REWRITE.md` A.9, issue #461);
an amber tint, border and label, the minor-issue colours, as the owner decided: at reading size the
neutral chip was hard to tell from a passed one; information for the author, never a review card, an
issue count or a revision round), a warning sign and a red tint, border and bold label, the
major-issue colours (**Auto-check flagged**: the excerpt does not state the sentence, whether or not
its review card was dismissed; none of such pairs is supported), a dashed circle and a dashed border
(**Not auto-checked**); the figures are `docs/ENGINE_REWRITE.md` A.9's. A cluster is flagged when one
of its keys is, passed when one key states the sentence and the others were judged, partly supported
when every key was judged and each states only part, else not auto-checked. The label is
the chip's accessible text and the citation card's status line, which is amber or red as its chip
is, as are the review overview's Citations icons. Every chip keeps its label at 4.5:1 or more in
both themes, hovered too: the a11y check in `app/e2e/citation-check.spec.ts` scans the Write view's
chips; the read-only chips share their classes. In dark the amber border is softened and the red one
lit, so flagged stays the louder of the two. Until the evidence loads chips show no
status rather than a wrong one. The pinned citation card (above) shows per cited work its entry,
and per key its status, locator and the whole excerpt, a file-with-a-cross icon when the source is
no longer in the project (the excerpt is still what the run read), and an icon button to the sources
drawer's bibliography (what the click opened before). Readers and reviewers see the same: it is reading. The
Source view shows markers as text, without chips or statuses. Whoever may start runs can ask for
the check of the citations as they now stand (issue #386, `CitationCheckButton` in the section
header, a scan icon; the palette's "Check the citations of this section" / "... of every section of
this chapter" / "... of the whole book"): a `citation_check` run on their key, one request at a
time. While it runs the button spins, its tooltip shows `n/m` sections, and a click cancels it; when
it ends the chips and the review cards refresh. A copilot suggestion that adds a citation is left
unchecked until someone asks. Typing `[@` in the Write view, pressing Ctrl+Shift+B (⇧⌘B; Ctrl+Alt+K still works where AltGr does not take it) or the editor menu's
"Insert citation" opens `CitationPicker` (`wysiwyg/citation-picker.tsx`) at the caret: the
section's sources searched by author, title, year or file name, arrows and Enter (or a click) to
cite one, a small field for a page (a slide for a deck; placeholder in the book language's term,
refused - `aria-invalid`, nothing inserted - when the file has fewer pages, its placeholder and
description the range, disabled for a file without pages; `Source.locatorCount`);
the citation atom replaces the typed `[@`
(`source_marker`'s `[kb_<id>]` / `[kb_<id>_page_12]`, a space added when it would be glued to a
word), Escape leaves the typed characters. The drawer's Citations view
(`bibliography-panel.tsx`) lists the bibliography of this section (the works its clusters cite) or
of the whole book, in the style's order, with the style picker (`GET /citation-styles`; a change
`PATCH`es the project and every chip re-renders at once) and a download icon whose tooltip says
PDFs and exports take the style from the next run. A `suggested` record is cited by the file
name, as in the book, until it is confirmed. An entry whose source has a `missing` or
`suggested` record carries that record-state icon, which opens the source's record editor
(`useUiStore.openSourceRecord`).

**Figures (issue #187, phase 5).** Pictures, charts and diagrams mined from the sources (and
pictures uploaded as sources: png, jpg, jpeg, webp, gif) are managed in the Sources dialog and
shown in the editor. The project layout follows upload-time jobs wherever the user is
(`useSourceJobsWatch`): while the project's sources have a queued or running job the source list
is polled, and the figures are refetched when mining ends, so the editor's figure list fills in
with the Sources dialog closed. The Export dialog's Markdown preview shows the bundle's
`figures/...` images as the project's figure thumbnails (`withFigureThumbnails`). The stored Markdown is the engine's (`engine/figures/markers.py`): a figure is
placed by a paragraph of its own, `![<caption>](fig:<key>)`, and referred to by `[fig:<key>]`;
numbers, label words and credits are never stored. `src/features/editor/lib/figures.ts` and
`figure-numbers.ts` port the engine's rules: numbers per chapter (top-level outline node, `3.2`) in
document order over every section's text (the open section's draft standing in for its saved
text), counting only placements that are top-level paragraphs of their own (the engine moves every
placement into one before storing; a `fig:` image inside a line is a hand edit, drawn as a small
unnumbered picture); a figure is printed and numbered once, at its first placement, and only when
it is printable (a kept figure of the project) - a later placement is drawn dimmed and struck
through, without number or id; captions are cleaned as the engine cleans them (`clean_caption`: no
bracketed parts, no emphasis at the ends, one line, at most 200 characters) and printed as the
written caption, else the figure's own, else its label; the label words per book language
(`Obrázek`/`obr.`/`Zdroj:`, `Figure`/`Fig.`/`Source:`, ... - the engine's tables) with the
reference capitalised at a sentence start and a no-break space before its number; the book
language as the engine resolves it from the spec (a `Language:` line in the requirements or topic,
else stopword detection over the title, topic, requirements and the outline's titles and briefs).
`src/features/editor/__fixtures__/figure-rendering.json` is rendered by both the engine's tests
(`tests/engine/test_figures_pipeline.py`) and the editor's (`lib/figure-rendering.test.ts`), so the
two cannot drift apart. A table picture the engine rebuilt as a table (issues #264/#281: its cells
confirmed by a second vision model; `SourceFigure.table` holds the rows) is drawn as a real table
in the Write view and on hover over its reference, under its own numbers and labels ("Tabulka 1.1",
"tab. 1.1"), counted apart from the figures as the assembly counts them; its cells are not
editable there. The source's figure gallery and the editor's figure picker mark it with a table
icon ("Printed as a table"); the gallery's single view shows the rebuilt cells under the picture.

- *Sources dialog.* A source with kept figures shows an image icon with their count next to its
  name (accessible name `12 figures`; the source list polls while any source job is queued or
  running, the open gallery polls its source's figures while its `figures` job runs, and the
  project's figures are refetched when a `figures` job stops running while the dialog is open). It opens the source's gallery
  (`figure-gallery.tsx`): a grid of thumbnails, each with an eye / eye-off button (exclude /
  include, `PATCH .../figures/{id}`) and its caption edited in place (`figure-caption-field.tsx`,
  saved with `useDebouncedMutation`, at once on blur; emptied, the source's own caption returns).
  Excluded tiles are dimmed; the ones the miner set aside (`excludeReason` other than `user`) are
  folded behind a chevron with their count. A tile opens the large view (full image, caption,
  exclude) with Left/Right moving through the figures and Escape back to the grid, focus returning
  to the tile of the figure last shown. The header's
  "Own work" toggle (`ownWork`) drops the source credit from all its figures.
- *Preview.* `remarkFigures` (`lib/remark-plugins.ts`) turns a placement paragraph into an empty
  `<figure>` carrying `figurekey`/`figurecaption`, a `fig:` image inside a line into a small
  inline picture, and `[fig:key]` into a `span` with `figref` (`figstart` at a sentence start);
  the sanitizer schema keeps exactly those attributes, and `rehypeAnchorSource` treats them as
  opaque (whole-element source offsets). `figure-view.tsx` draws them from `FiguresContext`
  (`useFigureEnvironment`, provided by the manuscript sheet): the thumbnail (the full image in a
  dialog on click), the caption line `<label> <number>: <caption>.` with `<source word>` and the
  source's citation chip (file name; page or slide in its tooltip; nothing for own work), and
  references as `obr. 3.2` links that scroll to the figure, with the thumbnail in a hover card
  (200 ms; on a hovering pointer or the keyboard's focus, not on a tap's focus; not while the
  selection toolbar, a pinned citation card or a form shows, #485). A citation chip followed by a reference in parentheses reads as one parenthesis when
  the style prints the cluster in one, as the book does: `(` chip `9, s. 3` `; obr. 3.2)` (#337).
  The Write view keeps the citation atom and the reference as they are typed. An unknown or excluded figure is an image-off placeholder with an accessible name
  (`Missing figure: <caption>`); outside the provider (artifact previews) every figure is one.
- *Write view.* A placement paragraph is a `figure` block atom drawn by the same renderer, with a
  pencil button (on hover; always where a finger may be the input) opening a small caption form that rewrites the alt text in the
  placement (`FigureCaptionPopover`; a press elsewhere or a scroll cancels it, and a caption that
  prints the same writes nothing); Backspace/Delete remove it like any atom and the source
  round-trips exactly. Controls inside an atom (the caption button, a reference's link) get their
  own keys and clicks (`stopEvent`), so Enter and Space activate them. A placement without a
  caption is named by the figure's own caption. `[fig:key]` is an inline `figref` atom (a typed reference becomes one when
  the block is read again; the serializer keeps its `[`). The header's **Figures** picker
  (`figure-picker.tsx`) lists the project's kept figures (`GET .../figures?q=`, debounced search),
  the section's own sources first: a tile places `![](fig:key)` (no caption written: the figure's
  own is printed) as its own paragraph after the block holding the caret (in place of an empty
  paragraph), its link button inserts `[fig:key]` at the caret. A figure already placed in the book
  shows its number, and its tile inserts a reference instead (a figure is printed once).
- *Word (issue #364).* A Word card next to LaTeX and PDF builds a `.docx` export run (`format: docx`) from the
  same document as the PDF and then offers its download; readers and reviewers download one that exists.
  The card says, in every state, that citations and the bibliography are static text (`FORMAT_NOTE`):
  they are rendered in the project's style, not fields a reference manager could update.
- *Export.* The export dialog's Markdown download is the run's `markdown_bundle` (`<name>.zip`, the
  Markdown with its `figures/` folder) when the run made one, else the `.md`. Next to the base run, a rebuild button (tooltip "Rebuild with the current text")
  starts an export run that builds the Markdown, LaTeX and PDF from the text and citation style as they are now
  (issue #236); every card then offers the newest files: a build finished while the dialog is open, else the
  base run's latest succeeded export, else the base run's own. Beside it, a warning icon with a count (issue #466;
  only when there are any) lists that export's warnings - a placed figure no source has, a cited source
  without a record, an outline changed since the base run - so nothing is missing from the files unsaid. Export runs are not offered as base runs. It is `aria-disabled` with its reason outside an editable Write view.
- *Alt texts (issues #459, #480).* The export dialog's header has a figures icon (when the book places pictures)
  with the number of pictures whose alt text nobody confirmed (a check once all are); it opens the **Figures**
  dialog (`features/alt-texts/figures-dialog.tsx`): every placed picture in book order, its caption, the sentence
  that refers to it and its alt text, which an editor confirms, corrects or writes and the vision model can draft.
  An export carries only a confirmed alt text; any other picture gets its caption as the alternative text. So
  when the current text places such pictures, the top of the dialog's body says so in words (the owner asked for
  them here; `features/exports/components/alt-text-warning.tsx`, wording in `lib/alt-text-gap.ts`): "Alt text not
  confirmed in sections 1.2, 2.1 and 3.4 (5 figures). These figures are exported with their captions as the
  alternative text." (one section, one figure: "section 2.2 (1 figure). This figure is exported with its caption
  …"). More than six sections: the first five and "and N more". The sections come from `GET …/figures/placed`
  (`nodeId`, `sectionNumber`, `sectionTitle`; a figure placed twice is listed, and printed, once, at its first
  placement; one in a deleted section is neither). The text takes the keyboard focus; its tooltip lists every
  section with its title, and a screen reader reads that full text. A `status` region mounted with the dialog
  (`AltTextAnnouncement`) is filled a moment after the warning shows, so it is announced on opening and whenever
  it appears. Its **Review** button (only
  for a role that can edit) opens the Figures dialog on the first such picture (`ui-store.openFigure`); a reader
  or reviewer sees the warning without it and can still look through the figures from the header icon. The
  dialog shows its skeleton until the figures are read, so the warning never pushes the body down after it
  rendered; once every picture is confirmed it is gone (the Figures dialog writes each save into the same
  query). The export run itself names the same sections in its warnings (engine, see
  `docs/ENGINE_REWRITE.md` A.16), so an older export says why its pictures carry only their captions. The two
  can differ: the dialog speaks of the current text, the run's warning of what that export printed (an export
  of an outline changed since its base run prints the base run's text; a figure whose picture file is missing is
  left out of the export, so its warning does not name it).

**Margin workspace: anchors, comments and highlights (issue #182, phase 2).**
Human comments live in the margin, a `bg-muted` column (376px by default; on wide screens a
handle on its left edge resizes it between 300 and 640px, remembered in `useUiStore.marginWidth`;
the narrow-screen side sheet keeps the default) that replaces the
old right pane's role.

*Right column.* `features/editor/margin/right-pane.tsx` is the close button and the slot
the open section portals its margin into (`MarginHostContext`), because the sheet owns
the comment data and the text geometry. There is no Margin | Copilot switch, no tabs and
no legacy drawer any more (see *The legacy drawer is gone*). Below 1280px
(`components/layout/use-right-pane.ts`, hook `useRightColumn`) the column is a managed,
non-modal **side sheet** over the editor's right edge: it opens from the toolbar button
or when a comment or prompt is started, closes with its close button, on a press outside
it (dialogs and menus it opened are exempt, and so are the copilot's own entry points, the
header Copilot button and the selection bar, which open the sheet themselves: closing it
first moved the editor under the pointer and lost the click) and on Escape from anywhere
(an open dialog owns that Escape; a composer and the prompt window stop their own), and
while it is open the editor pane gets matching right padding so the text being commented
on stays visible. Its open state is the unpersisted `ui-store.rightOverlayOpen`, so
opening it on a narrow screen never changes the saved wide-screen preference
(`marginOpen`).

*Data.* `api/queries/comments.ts` (`comments.forNode`, create/update/delete/resolve
mutations): resolve and delete are optimistic (the card or badge moves at once,
errors roll back and toast the server's message); create and edit take
`{ optimistic: false }` from the cards, because their composers stay open until the
server answers. Every write refetches the node's threads and the outline lists, and a
successful `contentMarkdown` save also refetches the node's comments (the server
re-anchors on save). MSW mocks (`mocks/handlers.ts`) implement the endpoints,
including a stand-in for that re-anchoring. Outline rows show **open comments**
(yellow, round, a message bubble) and **pending suggestions** (amber, square, a bot - the
margin cards' icons, issue #307) as icon-and-count pills from
`openCommentCount` / `pendingSuggestionCount`
(`features/outline/components/node-count-badges.tsx`, `role="img"` with the kind in
the accessible name and tooltip).

*Anchors.* `features/editor/lib/anchors.ts` is pure TypeScript: W3C text-quote
anchors over the Markdown source with **code-point** offsets (`CodePointIndex`
converts to the UTF-16 offsets CodeMirror and the DOM use). `makeAnchor` records the
quote and up to 32 code points of context. `resolveAnchor` tries the stored offsets
(accepted only if the quote is unique), then exact matches, then a whitespace-
normalised match, then a bounded fuzzy match, else it orphans (a false positive is
worse). Among exact hits, context decides, never word boundaries: hits where the
stored prefix *and* suffix both agree in full, then hits where one side does (then
distance to the stored start); a context shorter than 32 code points means the quote
was at the text's edge and only agrees with a hit at that edge; a quote under 12
characters or 3 words is never accepted without one side agreeing, even as the only
hit; ambiguity orphans. Fuzzy matching (Sellers alignment near seed hits or the stored
offset; span capped at 1.1x the quote, snapped to word boundaries; head/tail matching
beyond 2,000 characters) is only for quotes of 12+ characters and 3+ words.
`mapRangeThroughChange` / `diffChange` / `mapAnchorThroughChange` shift anchors
through edits.

*Keeping anchors right while a section is open.* In the Source view
`lib/cm-anchor-highlights.ts` is the single source of truth: one module-level
`StateField` tracks every located range through CodeMirror's own change sets (the
start edge is non-inclusive, so text typed right before a highlight stays outside it;
an edit that swallows a range flags it deleted), draws the visible ones as mark
decorations, and reports positions back after each edit (`onHighlightsMapped`).
`hooks/use-anchor-positions.ts` merges that into React state: a new comments list
re-resolves only rows whose `anchor` object changed (react-query keeps identity for
unchanged ones). A row whose `anchor` changed because the server re-anchored it keeps the
editor's position when it has one (typing inside a commented range across an autosave
does not make the highlight or card blink), takes the server's only when it has none or
the text was replaced from outside, and an orphan stays an orphan (never goes back to
"pending") when the server also says it has no place. An anchor with no position is
searched for again (fuzzy included, one at a time, never in render) a
moment after the text last changed, using what the anchor looked like last (quote and
context as edited, remembered while it was located) rather than the server's copy,
which goes stale around the user's edits; so deleting the quoted words orphans the
card (after that short search) and undoing brings it back. Until the search has failed
once a card is *pending*, not orphaned; the search runs at most once per text and anchor,
and quotes over 500 characters are matched by their first and last 200 (an alignment of
a long quote would take far too long). The read-only Write view's text only changes from outside
(server content), which re-resolves every anchor from its quote (`resetKey`); it has no
edits of its own to map. The decoration field is only pushed to when the resolved
set really differs from what it holds (never per keystroke) and never during an IME
composition. Anchors are never PATCHed; the server re-anchors on content save.
Section text is counted over LF: a CR LF section is normalised on load
(`lib/eol.ts`), as CodeMirror does, and the anchors' quote and context are normalised
the same way.

*Server content changing under an open editor.* The draft is no longer seeded once.
When the node's `contentMarkdown` changes on the server (an accepted suggestion,
another editor) and the editor has no unsaved edits, `ManuscriptSheet` adopts it and
re-resolves the anchors; with unsaved edits it keeps the draft, **holds autosave** (the
save status stays unsaved, and the blur or `Ctrl+S` flush does nothing) and shows a notice
that makes overwriting an explicit choice (issue #364): *Compare* opens the comparison
(`SectionConflictDialog`, from `POST .../compare` with the draft: struck through what only the
other version has, underlined what only the draft has), where *Keep mine* saves the draft over
exactly the version shown (based on its hash: a newer one arriving meanwhile is refused again) and
*Take theirs* replaces the draft without saving; *Take theirs* is also on the notice. Keeping the
draft is only offered next to what it would overwrite.

*Usage (issue #364).* `features/usage/usage-panel.tsx`: a table of what runs and copilot requests
consumed over 30 days, 90 days or all time - per project in the Account dialog (one's own), per
person in Project settings (owner only, `can.usage`), per account or per project on the Accounts
screen (administrators). Its columns are what is counted (Runs, with a key icon for those on the
starter's own key; Copilot; Tokens; Cost, with a mark for runs and requests that reported no price)
and a Total row; source jobs and search embeddings are not recorded and so have no column.

*History (issue #364).* The toolbar's History button (Markdown sections) opens
`SectionHistoryDialog` (its own lazily loaded chunk): the section's earlier texts from
`GET .../versions` - what runs wrote with the draft and review rounds of each run, people's saves
(one per editing session: each mounted editor sends its own random `editSession` with its autosaves),
accepted suggestions, restores - with who and when; the chosen one is
compared with the saved text now (`POST .../compare` with its text: struck through what only the
text now has, underlined what only that version has, i.e. what restoring would change) and
*Restore* (editors and owners; not while a run writes the section or a "changed elsewhere" choice
is pending) saves it like an accept does: the pending edits are saved first, autosave is held, the
restore is posted with the baseline hash, and the returned text is adopted (or, when something was
typed meanwhile, the notice offers the choice). The comparison dialog of a conflict names who wrote
the other version and when, from the newest history entry.

*While a run will replace the section* the editor is read-only, with a notice: a regenerate run
writing it (`status: drafting`), or a full run queued or running while the section is not
content-locked (the run's import replaces every unlocked leaf; the server refuses such a save with
`run_active`). Locking the section from the toolbar makes it editable again (not for a LaTeX-only
section, which cannot be locked); no lock can be lifted until the run finishes (the toolbar's and the
outline row's toggle and *Unlock all* are disabled with the reason, `useFullRunActive`). Edits the server
refused stay in the editor; the leave guard still asks before they are discarded. Text applied from
outside is kept out of CodeMirror's undo history (`transactionExtender` on the
`ExternalChange` annotation), so `Ctrl+Z` cannot bring back what the other side replaced
and autosave it, and the highlights are pushed again once the replace has landed. Cards
reach this through `MarginCardContext`: `applyServerContent(markdown)`, `hasUnsavedEdits()`
and `flushEdits()` (resolves when nothing is pending or in flight; rejects on a failed
save or while saving is held), so an Accept can wait for an in-flight save, warn about
unsaved edits and then adopt the rewritten text.

*Freshness.* The open section's threads and the outline's badge counts are fetched again
every 15 s (`COLLABORATION_POLL_MS`; paused while the tab is hidden), so a second user's
comment, reply or badge shows up without any action. The outline is refreshed from its head
list (`outline.flat`, issue #445): an unchanged outline is an empty `304` (the client sends
`If-None-Match` itself; API requests bypass the browser cache), rows whose `rev` is unchanged keep
their texts, and only changed rows are fetched again (`?ids=`), also after the studio's own saves
invalidate the list. A section's own content is not polled: another editor's change arrives
with the next refetch of the node (focus, remount).

*Highlights.* Write view: `markdown-view.tsx` is memoised and its parsed element
depends on the Markdown alone, with module-level component overrides reading chips'
data through context, so highlight, focus, filter and citation changes never re-run
the remark/rehype/KaTeX pipeline or replace the DOM the reader's selection lives in.
Highlights are painted with the **CSS Custom Highlight API** (`lib/write-highlights.ts`:
one highlight per kind plus a prioritised focused one; opaque pieces such as math and
citation chips get a `data-anchor-hit` attribute and an outline instead; a click is
hit-tested against the painted rectangles under the pointer, shortest range first, so a
click beside a line's end or on a nested highlight's neighbour picks the right card and
link/chip clicks go through). The registry is document-wide, so every `MarkdownView` adds
to one union per kind and an instance without highlights never touches it. Where the API is missing the ranges are
wrapped in `<mark>`s by rehype instead (`lib/rehype-anchor-source.ts`), which does
re-run the pipeline when they change. Both use the `position.offset`s remark keeps
(UTF-16, mapped back through `normalizeDisplayMathMapped` because `$$..$$` lines are
rewritten before parsing). Every positioned text piece is wrapped in a
`span[data-src-start/end]`; text whose value differs from its source (escapes,
entities, block-quote line prefixes, collapsed whitespace) is aligned character by
character (`lib/source-map.ts`), `remarkCitations` positions the pieces around a
citation the same way, and fenced/indented/inline code text gets positions too. Math
and citation chips are highlighted as a whole (display math as a block). Colours and
underline styles are CSS variables in `index.css` (comment solid, suggestion dashed,
review dotted, resolved double, unsent draft wavy). Measured in both themes: plain text and
links on every fill keep at least 4.5:1 (Write light 4.66, Write dark 4.64, Source light
7.35); in Source dark every syntax token on a highlight is no worse than the same token
off it (the theme's own low-contrast tokens, such as its comment grey at 3.9:1, are not
touched); every underline is at least 3:1 against the page. In dark the fill keeps the
lightness of its surface (relative colour on `--anchor-surface`, registered with
`@property` so `::highlight()` receives a resolved colour) and only moves hue and chroma,
so the tint is modest there and the underline style carries the distinction. A fill spans the whole
line and runs on unbroken across wrapped lines: `::highlight()` can only paint the text's content
area, so the manuscript serif (STIX Two Text, 1em of ascent + descent) is re-declared in `index.css`
with `ascent-override`/`descent-override` adding up to the prose line height (1.625em) and keeping
ascent - descent as it was - the baseline does not move at any line height; the Source view's marks
are padded out to their line instead. Side effects, intended: the caret in serif prose is as tall as
the line, and a margin card aligns with the top of the line its range starts on; a fill still breaks
around math and citation chips, which keep their own tint and ring. Clicking a highlight
focuses its card and focusing a card (Tab or click) reveals and focuses its highlight.

*Selection.* In the Write view every positioned text piece carries its Markdown
offsets; `lib/dom-source-selection.ts` maps a DOM `Range` back to a source range
(per-character alignment; boundaries in math, chips or other opaque output snap to the
enclosing source node; element boundaries move to the nearest tagged text; edge
whitespace trimmed) and `hooks/use-write-selection.ts` publishes it, with `Ln, Col`,
to the selection store. `margin/selection-layer.tsx` owns everything that follows the
selection (the store subscription, the toolbar, the shortcuts), so a selection change
re-renders only it, never the sheet. The toolbar floats over a non-blank selection in
either view and is hidden while the selection is out of view; it offers **Comment**
(`Ctrl+Shift+M` with the text focused, `Ctrl+Alt+M` as a secondary key; with only a caret inside a highlight the same
shortcut instead moves keyboard focus to that highlight's card; Escape dismisses the
bar), **Prompt…** (`Ctrl+Shift+Space`, `Ctrl+Alt+P` as a secondary key) and the quick chips (`Add proof`, `More rigorous`,
`Shorter`, `Cite`), and never takes focus or the selection. The copilot's buttons render
only with their handler in the card context (there is no feature flag any more), so a LaTeX-only
section, which the server cannot anchor, shows none.
**Keyboard-only commenting and prompting work from the Source view and from the editable Write view**: the read-only Write view has
no caret, so there a keyboard user can read the cards but cannot start one (the header
Copilot button, which prompts about the whole section, works in both views).

*The margin.* `margin/margin-panel.tsx`: filter *All · Comments · Suggestions ·
Review*, *Show resolved (n)* (resolved threads hidden by default), *Comment on the
whole section*. Each card sits at the y of its anchor's first line (`geometry.ts`:
painted ranges in Write, `coordsAtPos` in Source), stacked top-down by the pure
`margin-layout.ts` (`layoutMargin`; the *snapped* card keeps its y and the cards above
it are pushed up). A card is snapped when it was focused deliberately: a click on the card
itself or Tab onto it, a highlight's focus request, a reveal. The click keeps the card where
it is on screen - the text pane is scrolled by exactly the displacement the snap causes, so the
text comes level with the card and nothing moves under the pointer (the focused card's `top`
does not animate for the same reason). A click on a control inside a card (Reply, Fix with
Copilot, Accept…) only focuses it: no snap, no scroll. Section-level and orphaned cards are pinned at the top of the text
column (they scroll away with the text); an anchor that resolves but has no rendered
highlight in the current view is placed by the nearest positioned block and labelled
*Not shown in this view*. The card lane never scrolls by itself: it is translated by
the text pane's scroll position (set on the element, no re-render), a wheel over it is
forwarded to the text pane, and the text pane is given extra bottom space when cards
are stacked past its last line, so the text can always be scrolled to both ends with
every card level with its text. Anchor and card-height measuring is batched per
animation frame (anchors far from the viewport keep their last measure until scrolled near,
so CodeMirror's height revisions do not re-lay out 150 cards on every wheel step). The extra
scroll space is a spacer *inside* the Write view's scroll content (CodeMirror: bottom padding of
its content) and is recomputed whenever the geometry reports the content height changed; a
card revealed by the panel (a suggestion started from a chip, the prompt window opening) is
scrolled into view only when it is not already in view, and a snapped card the layout pushed
out of sight is scrolled into view; a touch drag over the lane scrolls the text pane. Composers (new comment, reply, edit) stay open with their text until
the server accepts it (the new comment is written into the cache from the POST response before
it closes, so nothing disappears until the refetch), show the server's message on failure and
ignore a second submit; unsent text lives in `useMarginStore.drafts` (keyed `node:new`,
`node:reply:<thread>`, `node:edit:<comment>`), so it survives the composer unmounting (the
narrow side sheet closing, the right pane being closed and opened again) and is restored on reopen, cleared
on a successful send or an explicit cancel; after a reply or edit is sent or cancelled, a
reply is deleted, or a delete dialog is dismissed, keyboard focus returns to the card or the
control that opened it (to the text when the card itself goes away);
Reply/Resolve/Edit/Delete are disabled on an optimistic row; deleting a thread always
confirms; relative times tick (one shared timer). A LaTeX-only section (no
`contentMarkdown`) gets no range comments (the server anchors against Markdown); only
whole-section comments, with a note in the margin.

*Card registry (`margin/card-registry.tsx`).* `MARGIN_CARD_KINDS: Record<CommentKind,
{ label, icon, Status?, Quote?, Body }>`: `MarginCard` is the shared frame (position,
focus, header, quote area, body) and each slot takes `{ thread, ctx, approximate }`.
`Status` is the header's right-hand side (default: Orphaned / Whole section /
Resolved badges), `Quote` the quote area (default: the quoted text), `Body` everything
below. A review card puts severity/type pills in `Status` and the issue in `Body`; a
suggestion card its working / ready / failed state in `Status`, its diff in `Quote` and
its actions in `Body`; `ReadOnlyCardBody` is the fallback for a kind this client does not
know. `MarginCardContext` is `{ projectId, nodeId, currentUserId,
restoreEditorFocus, applyServerContent, hasUnsavedEdits, flushEdits, holdSaving,
sectionNumber, serverAnchor, editBlockedReason, revisable, rewriteBlock, knownIds, startRevision,
onSendToCopilot, onFixWithCopilot, onTryAgain, onCommentSent }`. `ComposerDraft` in `margin-store.ts` is a discriminated union
(`comment | prompt`; every kind carries `anchor`): the margin positions and highlights any
draft from `anchor` alone and renders it through `COMPOSER_KINDS`
(`margin/composer-registry.tsx`), so a new kind of draft is one union member and one entry.
The pinned items (the review strip, section-level and orphaned cards) are laid out like
cards by `layoutMargin`, so the cards beside the text are pushed down by them instead of
hiding under a header.

*Known limits.* The CSS Custom Highlight API is absent in older browsers (the `<mark>`
fallback re-parses the Markdown when highlights change). Text the aligner cannot map
falls back to whole-node granularity, and a Write selection inside a KaTeX formula
snaps to the whole formula. After a long run of edits around an orphaned anchor its
quote may be gone for good; it is then kept as an orphan, never deleted. A CR LF
section is saved as LF the first time it is edited, and until then a freshly created
multi-line comment used to be orphaned server-side (the server counts the CR LF text); the
quote and its context are now sent with CR LF, which the server matches, and it is
re-found by its quote in the editor. `::highlight()` supports colours and text decorations
only, and not every browser paints the underline style there, so on such a browser the kinds
are told apart by the tint alone (the Custom Highlight API itself is feature-detected and
the `<mark>` fallback used where it is missing, but the decoration support inside it is not
detectable cheaply). In the Source view CodeMirror
estimates the height of lines it has not rendered, so a card for an anchor far from the
viewport can sit a few pixels off until the text is scrolled there.

*Review cards (issue #164's design, built once here).* `margin/review-card.tsx`, filled from
the API's `kind=review` rows: `Status` is the severity pill (**Major**, destructive tint, warning
triangle; **Minor**, warning tint, circle: told apart by word and shape as well as colour) and the
type chip (`consistency:term` shows as *Consistency: term*), plus *Outdated* (a newer review no
longer reports it but replies keep it) and *Dismissed*. `Quote` is the anchored quote; `Body` the
description, a **Required fix** inset, the optional `replaceFrom` -> `replaceTo` chips (mono, struck
destructive tint to success tint; only when both halves are present), the provenance (*Reviewer*,
*Consistency check*, *Citation check*) and the shared thread controls: **Reply** (the API allows
replies under a review root), **Fix with Copilot** and **Dismiss** (the resolve endpoint; a dismissed
issue shows with *Show resolved* and offers *Reopen*; an issue the user resolved or deleted is not
re-created by a later import). The card's accessible name is the issue itself (`Review issue, major
Coverage: ...`), since reviewer cards have no author.

`margin/review-summary-strip.tsx` is the section verdict from `OutlineNode.reviewSummary`
(`okToKeep`, `issueCount`, `suggestedEdits`, `retrievalQueries`, `reviewedAt`): a compact **fixed
header above the card lane** (the cards scroll, it does not), shown with the **All** and **Review**
filters: the pill (*Needs revision* / *OK to keep*; `okToKeep` with `issueCount` 0 says *No issues
found*), `N major · M minor` counted over the *open* review cards (a dismissed one is not counted),
when it was reviewed, the reviewer score if a run produced one (`reviewerScore`, never yet; it used
to be the Review tab's badge) and two links, *Suggested edits (N)* and *Searches that would find
missing evidence (N)*, that open a scrollable panel over the cards (one at a time; Escape closes it);
for a section the review revised, an icon button opens what the review changed (above).
The header sits above the lane, so the lane starts lower than the text pane: `MarginPanel` measures
that offset and keeps cards clear of it (`layoutMargin`'s `minTop`). A section reviewed before review
rows existed (no `reviewSummary`, no review cards, but a non-empty `reviewerNotes`) shows those old
notes as a plain *Review notes (previous run)* panel in the same header; once cards exist the notes
are never read. #164's collapse/expand-per-card design is **superseded** by the margin layout: a card
is always open, and a description or required fix longer than a few lines is clamped with *Show more*,
so one issue cannot take the whole lane. Cards with no anchor stack at the top, majors first, then
oldest, then by id; an unknown or missing severity reads as Minor, the server's default.

*The prompt window (`margin/prompt-window.tsx`).* One window, three entry points, one result (a
suggestion card): the selection toolbar's **Prompt…** (scope locked to the range; the quick chips skip
the window and send at once, range scope, that one parameter), the **Copilot icon in the editor
header** (scope = the whole section) and **Try again** on a suggestion (prefilled from its
`instruction` and `params`). It is a card in the margin at the selection (a `prompt` member of
`ComposerDraft`): a scope pill (*Selection · N sentences* / *Section §x.y*), the instruction box,
the parameter chips as typed fields (`more proofs`, `more examples`, `more rigorous`, `shorter` /
`longer` (mutually exclusive), `cite sources`, `fix N issues` = the open review cards in scope as
`fixIssueIds`, `address N comments` = the open comment threads in scope as `addressCommentIds`;
a chip with nothing behind it is disabled; scope for a selection is what overlaps the range) and two
verbs: **Revise** (default) and **Rewrite**, available for the whole section only, with nothing
else set and not from a thread (the API 422s those, so the toggle refuses with the reason, shown as
text under the toggle, not only as a tooltip). Whether a Rewrite can start at all is worked out up
front, as the old copilot panel did, from the section and the run lane: not a leaf, content-locked,
no `cliKey`, no resumable run, a regenerate already queued, a run busy; each with its old wording and
way out (*Start full run*, *Unlock content*). A Rewrite replaces the section through a run, so sending
it asks first (*Rewrite this section?*), and a refusal the API still makes is mapped to words (known
reasons) or a generic line; a raw server string, ids included, is never shown. For a LaTeX-only
section Revise is unavailable (with the reason) and the window opens locked to Rewrite. "Regenerate
again" on a run page opens the section with the window on Rewrite, filled in with that run's
instruction (`?copilot=rewrite&instruction=`, consumed once).
`Ctrl+Enter` sends from anywhere in the window, `Escape` closes it (and forgets its text); focus
goes into the box when it opens and back to the Copilot button (or the text) when it closes. Unsent
text lives in `useMarginStore.drafts` and the options and verb in `promptExtras`, one pair per
scope (`prompt:section`, or `prompt:range:<start>-<end>`): opening a window never deletes another
scope's draft, reopening the same scope restores both, and an unfinished prompt (or a comment with
text) is saved per section when the section is left and restored when it is opened again. A press on
the editor that closes the narrow side sheet therefore loses nothing. Refusals are shown **inline**, in words, never as a
status code: `section_empty`, `node_generating`, `anchor_orphaned`, `revision_in_progress`,
`llm_key_required` (with an *Account settings* shortcut), `llm_not_configured`, `too_many_revisions`,
`section_too_large` (suggests selecting a passage); a Rewrite's refusals (no previous run, locked
node, queue full) are shown as the API sent them. Starting a revision first awaits
`ctx.flushEdits()` (the server revises the *saved* text). A Rewrite that started toasts that it
became a run, with a *View run* action, and the run is followed by its id (`trackRun`) so a short run
that starts and ends between two polls of the run list still refreshes the outline and toasts its
outcome. A comment (or reply, or an edit that adds the mention) that mentions `@copilot` is a prompt:
the mention must be plain text (not in code, not in a quoted line, not `@copilot.com`); the composer's
button then reads *Comment and ask Copilot*; the comment is created first, then a revision with
`threadId` is started and the suggestion arrives inside that thread; `Send to Copilot` on a thread and `Fix with Copilot` on a review card do the same
without typing (the review card sends `fixIssueIds: [id]`, with the card's range when it has one,
else section scope). `margin/use-copilot.ts` holds all of these; everything it returns is
referentially stable (handlers read the latest values through a ref), because the card context is
built from it and a context that changed per keystroke re-rendered every card on every keystroke.
Anchors sent to the server go through `lib/server-anchor.ts`: never an empty quote (a 422), offsets
only when they match the quote's code-point length, and no offsets at all for a section the server
stores with CR LF (the editor counts LF; the server then finds the quote itself, so for such a section
the quote and its 32-code-point context are sent with CR LF line breaks, the form the server stores,
or the context would not match). The prompt window builds its anchor from the passage's live range at
the moment of sending, not from the one captured when it opened, and says so if the passage is gone.
A request carries at
most 25 ids per list (24 with a `threadId`, which the server adds to one of them), and the chip's label
counts what is sent. One start at a time per section entry (chips, Send/Fix with Copilot).

*Suggestions (`margin/suggestion-card.tsx`, `suggestion-diff.tsx`, `lib/diff-view.ts`).* Every state
of the API's `kind=suggestion` row has its card: **running** (working pill with the elapsed time,
the instruction, a Retrieve / Revise / Compare step list and the live stage line from the progress
events, a polite live region announcing the change, **Cancel** for its author only), **pending**
(the diff, the model's summary, `changesMade`, `warnings` and `droppedCitations`, **Accept**,
**Reject**, **Try again** with *Edit the instruction…* / *Ask again as it was*), **failed** and
**cancelled** (the `error.code` in words, **Try again**, **Dismiss** = delete; they stay in the margin
until dismissed; `llm_model_unavailable` shows the server's message, which names the model, and leads
with **Choose a model**, which opens the project settings, for whoever may change them - issue #431) and **accepted** / **rejected** (compact, hidden with the resolved ones by default). A
suggestion that arrived in a comment thread renders as a block inside that thread's card with the
same parts. The diff is built by hand from `payload.hunks` over `originalMarkdown`: removed text on a
destructive tint with a strike-through and "Removed:" for screen readers, added text on a success
tint, underlined, "Added:", each with a little unchanged text around it (context stops where the next
hunk's changed text begins; for a range suggestion it never leaves the range, so the card shows the
range's before/after). Hunk offsets are **Unicode code points** into `originalMarkdown`: every
offset goes through `CodePointIndex` before slicing, context is never cut inside a surrogate pair, and
a CR LF original is shown with LF. Only the first three changes show until *Show all N changes*; a
very long change is clamped until asked for. A section suggestion with several changes has a checkbox
per change (the selected ones go as `hunkIndexes`, *Accept 2 of 3*; the card notes that a partial accept
leaves the linked comments and issues open, as the API does). A pending suggestion whose own range
(the row's anchor, re-anchored with the text; `payload.anchor` is the range in the original, which
clips the diff) is gone says it can no longer be accepted (the server refuses it as `stale`): Accept is off and *Try
again* is the primary action; a section
suggestion made against an older text than the section now has says it may be refused. A model
that handed the text back unchanged shows its explanation with the usual **Accept**, **Reject**,
**Try again** (issue #434): Accept changes no text and closes it as accepted, dismissing the review
issue it was asked to fix with the explanation as a reply in that card's thread, written by
**Copilot**; Reject leaves the issue open. A proofread with nothing to correct still says so and offers
Dismiss. A finished suggestion
from the node list has no `originalMarkdown` but keeps its hunks: its card shows the removed and added
text without context (only the applied changes after a partial accept). Dismiss is offered only to
the person who may delete the row (its author, or anyone for a row nobody authored); a cancelled
suggestion says "You stopped this revision" only when `payload.cancelledBy` is the signed-in user.
Try again on a range suggestion whose range is gone opens the window (which says the scope is now the
section) instead of silently widening it, and "Ask again as it was" drops references to cards that
were deleted since; *Try again > Edit the instruction…* keeps the issue and comment ids the first
request was about (a retry never widens "fix this issue" to every open one), and moves focus into the
prompt window it opens (the menu does not hand it back to its button). The suggestion's
range is highlighted in both views in the suggestion style and focusing the card focuses it.
Progress: `margin/suggestion-progress.ts`'s `useSuggestionStreams` (mounted by the open section, not
by the cards, so a filter or the side sheet cannot lose it) follows every running suggestion by id
- also after a reload - and on the terminal event writes the finished suggestion into the caches
and the outline row's `pendingSuggestionCount` badge; the badge moves on start, accept, reject, cancel
and failure without a reload.

*Accept (the data-loss-sensitive part, `margin/use-suggestion-actions.ts`).* The order is fixed:
`ctx.holdSaving()` awaits `flushEdits()` (the server accepts against the saved text) and then holds
autosave; the accept is posted with `expectedContentHash` (and `hunkIndexes` if partial); on success the
returned node replaces the section's cache entries and `ctx.applyServerContent(text, hash)` hands the
editor the new text: adopted at once (kept out of the undo history, via the `ExternalChange` path) when
nothing is unsaved; otherwise the draft stays exactly as typed, the "changed elsewhere" notice (Compare
/ Take theirs) is set **synchronously** and autosave stays held, and the hold's release
does **not** flush, so text typed while the POST was in flight can never be saved over the accepted
text. The hold is released in a `finally`; on any failure the draft is untouched, and `stale` and
`content_conflict` (the section is also fetched again) are explained inline on the card, not toasted:
mutations that handle their own refusal are marked `meta: { handlesErrors: true }` (start, accept,
reject/cancel, restore, and the section's content save), and the global `MutationCache.onError` still
reports them but raises no toast for them.
Neither an accept nor an undo waits for ever: the save-and-hold and the request each give up after
20 s (`requestTiming.timeoutMs`), the hold is released, the section and its comments are fetched again
and the card says to check whether the change was applied; a hold that completes late is released at once.
A second click (also during the save before the POST) is ignored and the buttons are disabled for the
whole action. While the notice is up, or after a failed save (`flushEdits` keeps rejecting while the
failed value is pending), Accept, Try again, Undo and a new revision are refused with the reason shown.
Node fetches in flight when an accept or undo starts are cancelled, and so are the ones still in flight
when the request has been answered, so a stale answer cannot restore the old text and hash afterwards. `Ctrl+Z` right after an accept does nothing useful (the adopted text
is not in the editor's history, by design), so a toast, *Suggestion applied · Undo*, offers the way
back: the same hold and adoption, a PATCH of the previous text guarded by the hash the accept returned
(refused, with a message, if the section was edited since), and for a full accept the comment threads
and review issues that accept had resolved are reopened. It says **Text restored**; the suggestion
stays *accepted* on the server (an undo is an ordinary content write), and this tab marks its card
*Accepted, then undone* until a reload.

*Content hash everywhere.* The server treats a content PATCH without `expectedContentHash` as
last-write-wins, so **every autosave** sends it: the hash of the text **the draft was based on**
(`baseHashRef`, kept beside the baseline text and moved only through `moveBaseline`: an adoption,
this editor's own successful save with the hash the server returned, a reply that is this editor's
own save coming back, Keep mine with the hash of the version the comparison showed), never whatever the node cache holds when the save runs; a save made on top of text the user has not seen
(an accept that landed meanwhile) is therefore refused as a conflict instead of passing with the newer
text's hash. The hash is the server's `contentHash` (the list rows carry none), hashing the baseline
text (`lib/content-hash.ts`) only where a response had none. A `409 content_conflict` is never retried over: the section is fetched again and
the existing "changed elsewhere" notice takes over (*Compare*, then *Keep mine* saves the draft over the
version shown, now based on its hash; *Take theirs* replaces the draft). A LaTeX-only section's save
sends the hash of the LaTeX it was based on. Autosave holds are kept
per reason (`useDebouncedMutation.hold(held, reason)`), so an accept in flight and a pending
notice cannot lift each other's hold. A node GET that began before a save is cancelled when the save
starts (`onMutate`) and again when it succeeds (`onSuccess`), and as a second line of defence the
adoption effect ignores a fetched node whose hash this editor has already moved past and whose
`updatedAt` is not newer than the last one it saw (`supersededRef`, `knownUpdatedAtRef`), so a read
that overlapped a save can never put the old text back. A save that fails for any other reason than
a conflict shows why in an inline bar above the text (the text is kept and saved again on the next
edit), not as a toast.

*Leaving with work the server does not have.* Typed-but-unsaved text, a failed save and an unanswered
"changed elsewhere" notice all count: choosing another section, adding a chapter or any route change
opens a confirmation (*Stay* / *Leave and discard*), and closing the tab shows the browser's own
prompt. *Leave and discard* sends nothing on the way out (the unmount flush is skipped, as it is
whenever the notice is up).

*The legacy drawer is gone.* Removed: `CopilotDrawer`, `CopilotPanel`, the Review tab
(`ReviewPanel`), `SectionSourcesCard` (its job lives in Chapter options and the sources drawer),
the Margin | Copilot switch, the `tab` search parameter (an old `?tab=review` link is dropped from the search state and from the
address bar), `ui-store.rightPane` and the aria names that mentioned the
copilot (`copilotOpen` / `toggleCopilot` / `copilotPane` became `marginOpen` / `toggleMargin` /
`marginPane`; the persisted store is migrated: `copilotOpen` -> `marginOpen`, `rightPane` dropped).
What lived only in the drawer and where it is now: regenerate with an instruction -> *Rewrite* in the
prompt window (with the API's 409 reasons inline); quick-action presets -> the chips; the event log
and the status footer -> the run page, which shows them and the cost; the stage timeline was
**removed with the drawer** (a real run's `RunEvent.stage` values are stdout log tags, not pipeline
stages, so a summary of them says nothing, and the runs page is out of scope for this issue; the run
page's event log still shows every event with its tag); the node's source scope -> Chapter options and the sources drawer;
the content-locked hint -> the header lock button. There is no run tray in the studio: run status
stays on the runs page and in the row spinners, and a running revision is the running state of its
own card.

**The editable Write view (issue #182, phase 5).** The Write view is a ProseMirror editor over the
section's Markdown whenever the section can be edited (Markdown, not being generated, a leaf; a
content-locked section is editable, the lock only protects the text against runs). It is the same
text the Source view edits, in the same `draft` string, through the same `handleChange` /
`useDebouncedMutation` path: base hash, autosave holds, the error bar, the "changed elsewhere"
notice, leave-confirm, and the flush on blur, `Ctrl+S`, view toggle and unmount are all unchanged.
The code is `features/editor/wysiwyg/` (the model, pure and unit-tested) and `components/write-body.tsx`.

*Source preservation (the guarantee).* The document is Markdown, anchors are text-quote selectors over
it and pending suggestions carry hunks against the exact stored text, so the editor never owns the
document: `wysiwyg/source-model.ts` does. `parse.ts` reads the section with the read-only view's own
remark pipeline (`remark-parse`, GFM, math, over the display-math normalised text) into *segments*,
one per top-level block: its exact source, the exact whitespace before it, and a position map per
textblock (`inline-map.ts`: editor offset <-> source offset, UTF-16 on both sides, built from remark
positions and the same character aligner the highlights use). Concatenating them gives the input back
byte for byte; opening a section, moving the caret and blurring change nothing and save nothing. An edit
is a ProseMirror transaction; `SourceModel.update` finds the top-level blocks that changed by node
identity (ProseMirror shares every node an edit did not touch) and
1. for typing, deleting and replacing text inside one run of text (`patch.ts`): changes the block's
   source by *exactly that text* - an `_emphasis_` stays `_`, an entity stays `&amp;`, escapes and hard
   breaks stay, the source change is the minimal one anchors are mapped through;
2. for everything else (Enter, joining, marks, lists, quotes, input rules, paste): writes only the changed
   blocks with the serializer (`serialize.ts`) in the document's own style (emphasis/strong delimiters and
   hard-break form detected from the text, list marker, numbering and tightness kept per list, setext
   headings and indented code kept), and leaves every other block's source slice and the whitespace
   around it untouched; the gap before a new block is the neighbouring gap (at least one blank line);
3. **verifies what it wrote, in context**: a block's source is parsed again with the same pipeline and must
   mean what the edited block means (`equivalence.ts`: marker characters, tightness, escapes and edge
   whitespace do not count; marks and text do; a formula, a citation, a reference or an automatic
   link equals its literal text, nothing else does - typed `<b>` or `![a](u)` is not HTML or an image).
   Then the written blocks are parsed again *together with the blocks next to them* (the block before,
   the gap, the written blocks, the gap, the block after) and must give the same blocks: a list item
   deleted down to `-` must not turn the paragraph above into a heading, a line typed under a list must
   not become part of it, `$$` or a code fence typed as a paragraph must not swallow the rest. When
   that fails the blocks are first kept apart by a blank line, then written by the serializer instead
   of from memory or by patching, then with stronger escapes (a `\` before punctuation, an entity, a
   line that would become a heading/list/quote/fence; then the inline syntax characters; then all
   punctuation; also emphasis written outside the punctuation at its edge and indented code written
   fenced); a block that cannot be written at any level makes the edit *refused* (the transaction is
   dropped, the DOM redrawn from the state, a toast says to use Source) - never saved as something
   else. Plain prose edits (letters, digits, spaces and mild punctuation inside a word or between words,
   away from the start of a line, next to nothing that is Markdown syntax) cannot change what anything
   means and are written without any parse; that is what keeps a keystroke in a 60 kB block at about a
   millisecond. Any other key in such a block costs a parse of the block and of its neighbours (about
   70 ms for 60 kB; neighbours over 48 kB are not re-read, a blank line between blocks is trusted).
Undo and redo give the source back exactly in the common case (a block, or a group of blocks with the
whitespace around them, that returns to a recent shape gets its recorded source, not the serializer's; a
long run of typing keeps the version it began from). The memory for that is bounded by size (a few
megabytes) and count, so on very large blocks or after very many changes the oldest shapes are gone and an
undo gives a source that means the same but may be written differently (an escape, a marker). The same
text written escaped and unescaped at different times is told apart by what replaced it (undo prefers
what an edit or a redo took away, redo what an undo took away); two writings of the same text that were
both recorded can still be confused. `parse(serialize(...))` is covered by property tests over random
documents, including a fuzz that compares the editor with an independent parse of the whole resulting
source after every step (blank-line gaps and single-newline gaps, `$`, `[@`, `\` and edge whitespace in play):
the bytes outside the edited block are identical, the maps equal a fresh read of the new source, and undo
restores the bytes.

*Exact limits of the guarantee.* (1) Edited blocks may change *that block's* source where Markdown
leaves a choice and the edit was not a plain text edit: entities (`&amp;` -> `&`), redundant escapes,
the extra characters of an emphasis style other than the document's (an `_` that would touch a letter
is written `*`), spaces at the start or end of a line (a space at the start of a line means nothing and
four would be code: they are not written, the editor still shows them), and the other items of a *list
or quote that is one top-level block* (the unit of rewriting is the top-level block, so an item's
neighbours are rewritten in the document's style when an item is restructured; typing in an item never
does that). (2) The whitespace around a block that was split, joined, added or removed is the
neighbour's (or a blank line); a block that is written next to one with a single newline may widen that
gap to a blank line to stay a block of its own. Two lists left adjacent with the same marker get different
markers: the later one, even outside the edited window - then only the marker characters of its items are
rewritten, nothing else of it (a list shown as an atom, such as a task list, is never rewritten: the new
list takes another marker instead); indented code that would be read as part of a list or quote above
it is written fenced. (3) An empty top-level paragraph has no source (Enter at the end of a block changes
nothing until something is typed), nor has one of only spaces or line breaks; an empty paragraph inside a
quote or item has none either, apart from an empty item. (4) A CR LF section is saved as LF the first time
it is edited (as in Source). (5) Text typed as `$x$` or `[@key]` stays literal text - it is the formula or
the citation only when the section is read again (reload, another view, external replacement); leaving
the editor changes nothing, in the document, the draft or the undo history. The rule for dollar signs: a
`$...$` (or `$$...$$`) on one line with something other than space inside its edges is a formula, any other
`$` gets a backslash (`costs \$5 and \$6`). (6) Emphasis cannot close against punctuation directly followed
by a letter in Markdown (`**「重要」**です`): the punctuation at the edge of emphasised text is written
outside the emphasis (`「**重要**」です`), so the mark is not on it when the section is read again; where even
that is impossible (emphasised code touching a letter) the edit is refused. (7) Text that would read back
as a construct the editor shows as an atom is escaped to stay text: `<` before a letter, `!`, `/` or `?`,
`![a](u)`, and `[foo]`, `[text][foo]` or `[^1]` when the section defines that label. An address typed
right before emphasis or an atom is written between angle brackets (`<https://x.y>`) or with its dot
escaped (`www\.x.y`), so that it ends where it ends. (8) A table, HTML or other block atom pasted inside
a list item or a quote becomes the text of its source there (an atom's source cannot carry the prefix of
a container); at the top level it stays an atom. The few other edits that cannot be written (`Backspace`,
a mark, a paste in an unusual neighbourhood: about one in a thousand in the fuzz) are refused with one
toast, not a series.

*Atoms (what stays raw).* Whatever the editor cannot represent faithfully is an atom carrying its exact
source, drawn by the read-only view's own renderers (KaTeX, citation chips, callouts, tables) and
edited in Source: inline - math (`$..$`, `$$..$$`), citations (engine markers `[kb_…]`, `[a; b]`,
legacy `[@key]`, `\cite{key}`; one atom per token even with several keys; a chip reads the source's
file name and page, `report.pdf, p. 3`, found through `Source.kbSourceId`, in both views), figure references (`[fig:key]`), raw HTML, footnote references, images, reference links, autolinks and
bare URLs, and the text of a `delete`; blocks - display math, **tables (atoms in this phase)**,
figure placements (see *Figures*),
callouts (`> **Theorem ..**` and the other four kinds), HTML, footnote definitions, link
definitions, thematic breaks, task lists, and any list or quote that contains a block atom or an
inline atom spanning lines (the whole top-level block is then one raw atom, shown as the read-only
view shows it). A construct the parser does not know becomes a raw atom; nothing is dropped or
normalised. Footnote and link definitions and raw HTML, which the read-only view draws as nothing,
are shown as their source in a dashed box so they can be found. Atoms are selectable, not focusable:
arrow keys move over them, `Enter` on a selected atom (or a double click, or the "Edit in Source"
label on a block atom) switches to Source with the atom's source selected; nothing inside the
editable region is a tab stop and a formula/chip/table has an accessible name
("Formula: x^2. Press Enter to edit in Source."). A citation is named as it reads, with its check
status and its keys, never by its key ("Citation (Vargo & Lusch, 2016, p. 5), Not auto-checked. Press
Space to open the passage and its check, Enter to edit in Source."; issue #367; the four statuses
read "Auto-check passed", "Auto-check found partial support", "Auto-check flagged", "Not
auto-checked"), and its title says
what a click does.

*Editing.* Typing, `Enter`/`Backspace`/`Delete` (split, join, leave a list), `Shift+Enter` (hard break),
`Tab`/`Shift+Tab` in lists only (everywhere else `Tab` belongs to the browser; `Escape` makes the next `Tab`, only that one,
pass even in a list), `Ctrl+B` bold, `Ctrl+I` italic, `Ctrl+E` inline code, `Ctrl+K` link (a small form by the selection: Enter applies, Escape cancels, an empty address removes the link, nothing selected outside a link puts the address in as linked text, an
address with another scheme than `http(s):`, `mailto:`, relative or `#` is refused with a message), `Ctrl+Z`/`Ctrl+Y`/`Ctrl+Shift+Z`, `Ctrl+S` (save now), `Ctrl+Shift+M` /
`Ctrl+Shift+Space` (the selection layer's). Markdown input rules: `#`..`######` + space, `- `/`* `/`+ `,
`1. ` (any number, `.` or `)`), `> `, ```` ``` ```` + space, `**x**`, `__x__`, `*x*`, `_x_`, `~~x~~`, `` `x` ``;
`Backspace` or `Ctrl+Z` right after a rule gives the typed characters back (the next `Ctrl+Z` goes on to
what was before the typing, never back to the conversion). Nothing converts inside code
(a code span or block), and `_` never inside a word (`snake_case` stays text). Block shortcuts
(`wysiwyg/formatting.ts`; each is one undo step and the same shortcut again takes it off): `Ctrl+Shift+1`..`6`
heading, `Ctrl+Shift+0` paragraph (⌘⌥1..6 / ⌘⌥0 on a Mac, which keeps ⌘⇧3/4/5 for screenshots; the old `Ctrl+Alt` digits stay as secondary keys), `Ctrl+Shift+7` numbered list, `Ctrl+Shift+8` bullet list (on the other
kind of list they switch it; a list made next to one of its kind joins it), `Ctrl+Shift+9` block quote
(`Cmd` for `Ctrl` on macOS). Keys are matched by character, so `AltGr` (`Ctrl+Alt` on Windows) still types
`~` or `` ` `` on layouts that put them there. *Headings are relative to the section*: the assembled
document gives a section of outline level L the heading `#` x (L+1) (`engine/assemble/markdown.py`), so a
body heading 1 (`# ` or `Ctrl+Shift+1`) is written one level below that, heading 2 the next, capped at
`######`, and a section at outline level 5 or deeper has none (`#` stays text). A pasted heading above the
section's first level moves down to it (a paste inside a list or quote, or into a section without levels,
gives a paragraph). Headings are top-level blocks only (not in a list or quote; lists and quotes, by key or
by input rule, never wrap a heading or code), the constructs pandoc turns into LaTeX sections. The export
keeps them at these levels (the engine re-levels a body so its top-most heading sits right below the
section, which is where the Write view puts it; a section moved to another depth is re-leveled the same
way; section 4.6 of `ENGINE_REWRITE.md`). Paste: plain text is read as Markdown with the app's parser (blocks that begin on a new line stay
blocks, between the text around the caret; a fragment keeps its edge spaces; in a code block it is
inserted as it is); HTML goes through the schema (text, paragraphs, headings, lists, quotes, code, bold,
italic, links with an `http:`, `https:`, `mailto:`, relative or `#` address; other links, scripts, styles,
images, forms and tables degrade to their text). Raw HTML that is *in the Markdown* stays as an HTML atom
with its exact source, and the editor's own copy of an atom pastes back as that atom - but only
with this page's token and a source that reads back as the same kind of atom: HTML from anywhere else
has every `data-md-*` attribute stripped first, so a forged attribute cannot put markup into the draft.
Typed `<b>` is text (escaped). Copy puts Markdown on the clipboard. The editable region is a
labelled multiline textbox (`role="textbox"`, "Section text"), with a visible focus ring, in both themes.

*Highlights, selection, margin, anchors.* All card kinds are drawn over text through the same CSS Custom
Highlight registry as the read-only view (`lib/write-highlights.ts`'s `paintHighlights`; `<mark>` decorations
where the API is missing); atoms get `data-anchor-hit`. Source ranges become editor ranges through the
position map (`SourceModel.rangesForSource`), so a range over a formula, a citation or a table is drawn on
the atom. Clicking a highlight focuses its card (the same hit-test as the read-only view). The editor
publishes its own selection to `editor-selection-store` as code-point offsets over the Markdown (the
status bar's `Ln, Col` shows in Write now; `useWriteSelection` is off while the editor owns the
selection), so the selection toolbar's Comment/Prompt…/chips make anchors with exact Markdown
ranges. Margin geometry is `writeGeometry(region, locate)`; `data-markdown-root` is on the editor's
root. While typing, `EditorController` tracks every located range through each *source* change with
`mapRangeThroughChange` - the Source view's own rules (text typed right before a range stays outside,
inside grows it, deleting its words flags it) - and reports them with `onHighlightsMapped`, so
`use-anchor-positions` behaves as in Source: an edit that writes a block again reports its separate hunks (a
character-level diff of the old and new source, line-level first for very large blocks), and each range is mapped through
them from the last to the first, so text the edit did not touch keeps its anchor (bold on a word puts the opening
markers inside an anchor over it and the closing ones at its edge, outside it, as Source would); local positions are the truth while dirty, a refetch
moves nothing, deleting the quote orphans the card after the short search, `Ctrl+Z` brings it back.

*External replacement.* A `value` that is not one the editor produced (an accepted suggestion, "Load the
other version", another user's change) replaces the content with a fresh editor state: nothing of it is in
the undo history (so `Ctrl+Z` cannot bring back what the other side replaced and autosave it), the
anchors are re-resolved from their quotes by the sheet (`resetKey`), the caret stays at its source
offset. The editor's own texts handed back late by the owner are recognised and ignored. During an IME
composition neither highlight painting nor decoration updates touch the DOM, and a replacement waits for
`compositionend`.

*Switching views.* One draft string: nothing can be lost by toggling, and unsaved edits are carried (the
autosave timer keeps running; leave-confirm and the flush on unmount are unchanged). The selection is
carried through source offsets (Write -> Source selects the same range, Source -> Write puts the caret
there) and revealed only when something was selected or the editor had focus (a caret that was merely
reported does not move the text); the scroll position is carried as the same fraction of the scroll range
(roughly: the two views estimate heights differently); the undo history of each view starts empty when it
opens. "Edit in Source" on an atom is the same switch with the atom's source selected and revealed.

*First paint and loading.* The editor is its own chunk (`markdown-editor`): ProseMirror plus the model,
fetched when a Write view is first made editable. The read-only view paints first (it is the same
typography, in the same scroll container, so nothing moves) and is replaced when the chunk has loaded; the
read-only view, the Source view and the studio never load it (`check-bundle-budget.mjs` fails if anything
imports the chunk statically). Until then it is a busy, read-only textbox that already takes focus: characters,
Enter and Backspace typed meanwhile are kept and replayed into the editor when it exists, and a click that
put the caret in the text gives the editor the focus and the caret. If the chunk cannot be fetched the
section stays read-only with a notice and *Reload page* (it saves first); the browser remembers a failed
dynamic import for the page's lifetime, so a retry in place can never succeed - Source remains the way to
edit, and the stale-build recovery (`lib/stale-build.ts`) already reloads once by itself after a deploy.
Sections that cannot be edited (generating, a container node, LaTeX-only) stay the read-only view.
`VITE_WRITE_EDITING=0` (`false`, `off`; a build-time variable read in `features/editor/lib/write-editing.ts`
only, default on) turns the editable Write view off altogether: the Write view is then exactly the
read-only renderer and the chunk is never requested.

*Performance.* Only the edited block is written or verified per keystroke: the model's share is about
0.2-1 ms for plain prose in a block of any size (a source splice, no parse; the first read of a 100 kB section
takes about 100 ms), and a parse of the block and its neighbours for a key that is Markdown syntax; the rest is the browser's. Measured in a production build with Chromium and real keyboard typing in a
100 kB section (about 370 blocks, 600 formulas, 130 comment cards): about 21 ms
per key wall clock (including Chromium's input handling and the test driver), against 11 ms in the
Source view, no task over 50 ms; key press to painted frame p50 22 ms / p95 34 ms (Source 19 / 28 ms).
Without the three measures below the same section cost 43 ms per key. (1) Blocks away from the viewport
have `content-visibility: auto` (the browser otherwise lays out and hit-tests tens of thousands of KaTeX
nodes on every key: 38 ms against 19 ms), so the margin places a card whose text is in a block the browser
has not laid out at that block's position (`MarginGeometry.measure`'s `locate`, proportional inside the
block) until it is drawn; measured over a whole 29,000 px scroll range with 24 comments every visible card
was level with its text. Lists are indented with padding, not margin, because markers hang outside the
list's box and `content-visibility` clips them. (2) React saves the focused element's selection before
every commit by walking the whole contenteditable, which is made not to apply to the editor's element
(`keepReactOutOfTheEditor` in `wysiwyg/controller.ts`: its `contentEditable` property reads `"inherit"`
while the attribute stays `"true"`; it cost about 6 ms per key). (3) Formulas are rendered as HTML only (no
MathML copy; the atom carries its accessible name) and the status bar's counts are deferred
(`useDeferredValue`, which also helps Source).

*Very large blocks.* A section that is one 60 kB paragraph, or one list of 600 items, used to cost the model
about 71 ms (110 ms for the list) per key and kept a copy of the block per key (+118 MB after 700 keys). Plain
prose now costs about 0.3 ms in the model for either, whatever the size (`perf.test.ts` guards it with
generous limits), and the memory for an exact undo is bounded by size (a few megabytes) whatever the number
of keys, so the heap stays flat (35 MB at 0, 300 and 700 keys in Chromium). A key that is Markdown syntax in
such a block still parses it (about 70 ms for 60 kB). In Chromium, production build, key press to painted
frame for those two documents is p50 99 ms / 62 ms (p95 218 / 122 ms), against 369 / 567 ms (p95 868 /
1075 ms) in the Source view for the same text; the editor's own JavaScript is a few milliseconds of that,
the rest is the browser's layout of a single huge block (which the read-only view has too).

*Library choice and the budget.* Compared (gzipped, summed per module like `check-bundle-budget.mjs`, in this
build on top of the 1012.9 kB baseline, each as a lazy chunk with its own demo glue only): bare ProseMirror
(state, view, model, transform, commands, history, keymap, inputrules, schema-list) +88.6 kB; Milkdown
(core, commonmark, gfm, history) +148.0 kB; Tiptap (StarterKit + Markdown) +197.1 kB (standalone esbuild
bundles: 65 / 136 / 138 kB). Milkdown and Tiptap re-serialise the whole document with their own Markdown
serializers, which is exactly what the guarantee above forbids, so a block-preserving model would have been
written on top of them anyway; bare ProseMirror driven by the app's existing remark pipeline is the
smallest and gives the control. With the model, serializer, atoms and glue the chunk added +122.2 kB
(1135.1 kB total at first); after the review fixes (context verification, the link form, the clipboard guard) the
total is 1145.7 kB, and `BUNDLE_TOTAL_BUDGET_KB` is 1152 (the next 16 kB); the entry chunk is 188.9 kB (budget 300). The dependency refresh (#186) moved the budgets to 1184 kB total and
336 kB for all eagerly loaded JS (React 19.3's react-dom is 16 kB larger; Vite 8.4 emits the eager code as one chunk); the language menu (#185) took the total to the next 16 kB, 1200 kB, which also holds the Markdown shortcuts (#195, about +2 kB). Dependencies added: `prosemirror-model`,
`-state`, `-view`, `-transform`, `-commands`, `-history`, `-keymap`, `-inputrules`, `-schema-list`.

*Development hooks.* Outside production builds the editor's element carries `__md = { view, core }`
(`EditorDebugElement`) for browser checks and the route tests that drive it; `window.__mockDb` and
`window.__queryClient` exist in mock mode (`VITE_USE_MOCKS=1`) to put content in the mock database and have
the app read it.

*Known limits.* Tables, callouts and other atoms are edited in Source; lists or quotes that contain such a
thing are one raw atom. The unit of rewriting is the top-level block (see the limits above). A formula
typed as text is a formula only when the section is read again. Typing and deleting inside a textblock are made
from the browser's `beforeinput` event with the range it reports (`handleBeforeInput` in `controller.ts`), not by
reading the DOM back: ProseMirror's reader can run in the middle of Chromium's own editing command, before it has
moved the caret, which put the next character in front of the previous one (`e found thatW`) on the first edit
after loading. Composition (IME), spell-check replacements, drops and the rest still go through ProseMirror's
own reading. Files dropped on the editor are ignored. The editor tells Grammarly-style helpers to stay out
(`data-gramm="false"` and friends) and says `translate="yes"`. `keepReactOutOfTheEditor` is checked on a probe
element first and skipped (the editor is slower on long sections, nothing else) where the property cannot be
shadowed; `react-selection.test.tsx` fails if React stops walking a focused contenteditable on commit (the workaround
is then unnecessary) or if the shield stops keeping it out.

*Editor setup and the bundle.* The build aliases `@uiw/codemirror-extensions-basic-setup` to
`lib/editor-setup.ts` (`vite.config.ts`), a copy of its extension list without the autocompletion
popup and the lint keymap, which a Markdown source editor never uses and which kept 22 kB gzipped
(the completion machinery of `@codemirror/autocomplete`, of which only `closeBrackets` is kept, and
`@codemirror/lint`) in the
bundle. Line numbers, undo history, the default, search (the `Ctrl+F` panel), history, fold and
close-brackets keymaps, bracket matching and closing, selection drawing, rectangular selection and
the match/active-line highlights are unchanged. `@codemirror/commands`, `search` and `autocomplete`
(already installed as peers of `@uiw/react-codemirror`) are now declared as direct dependencies
because that file imports them. The alias is applied in the build, the dev server and the tests
(`test.server.deps.inline` runs `@uiw/react-codemirror` through Vite); `lib/editor-setup.test.tsx`
checks that the upstream import name resolves to the trimmed copy and pins search, undo/redo, bracket
closing and Tab indentation; and `scripts/check-bundle-budget.mjs` fails if
`codemirror-extensions-basic-setup` or `@codemirror/lint` appear in the bundle, so an upstream rename
or a config change cannot bring them back silently.

`routes/__root.tsx` mounts the app shell once (theme toggle, toaster, the
`NewProjectDialog` — reachable from both the hub and the studio header) and
owns the top-level `notFoundComponent`/`errorComponent` (the latter reports
to `src/lib/report-error.ts`, see `app/README.md`'s "Error reporting"
section).

## Keyboard shortcuts

One table holds every key of the app: `app/src/features/commands/bindings.ts` (`BINDINGS`, issue
#287), keyed by the command a key runs and the place it is listened for (`app` anywhere, `outline`
a row of the tree, `write` / `source` the two editors, `pane` the pane around them, `composer` a
comment or prompt box). Everything else is made from it: the Write view's ProseMirror keymap and
the Source view's CodeMirror keymap (`editorKeymap`, `editorKeys`), the outline tree's key handler
and the selection layer's listener (TanStack Hotkeys: `matchesShortcut`, `useHotkeys`), and every
hint - menus, tooltips, `aria-keyshortcuts`, the composers' "to send" line - written for the
platform (`shortcutLabel`: `Ctrl+Shift+B` on Windows and Linux, `⇧⌘B` on a Mac; menus and hints show the default key only; `shortcutAria` lists them all).
`Mod` is Ctrl, or ⌘ on a Mac. A key is the character it types, with TanStack Hotkeys' fallback to
its place on a layout that types no Latin letter there (Cyrillic) and for a Mac's Option; a key in
brackets (`[KeyM]`) is a physical key. A binding may have a Mac's own keys (`mac`, in place of `keys` there):
where macOS keeps a key (⌘⇧3/4/5) or the app always took Ctrl as well as ⌘ (the outline's undo,
`Ctrl+Enter` to send, Ctrl+⌥M). A character typed with AltGr never fires a Ctrl+Alt binding. Keys that only type or move the caret (Enter, Backspace,
Tab, `Ctrl+A`) stay in the editors' own keymaps. `bindings.test.ts` checks that every key is valid,
that no key means two things in one place, and the hints per platform.

Commands are registered by the components that own them while they are mounted
(`features/commands/registry.ts`, `useRegisterCommands`): the outline pane registers its own (undo,
redo, add chapter), and the selected outline row registers its menu - the same list the row's
context menu and "More" button show, with the same reasons when an action is refused.

### Command palette

`Ctrl+Shift+P` (⌘⇧P; `F1` too) opens the palette on the commands, `Ctrl+P` (⌘P) on go-to, from
anywhere once signed in - inside both editors and the outline's title fields too (`palette-keys.tsx`:
a capture-phase listener on the document, eagerly loaded and small: the key table and TanStack
Hotkeys' matcher; the palette itself, `command-palette.tsx` with `cmdk`, loads on first use). One box
with VS Code's modes: a leading `>` lists the registered commands, `?` the shortcut list and `%` the search in the book (below), no prefix goes to a section of the
open book or to another project (on the hub, projects). Pressing either key while it is open switches
the mode (cmdk's own Ctrl+N/P bindings are off for that). Up/Down move through the list and wrap,
Home/End jump, Enter runs, Escape closes; the focus goes back where it was and only then does the
command run, so what it opens keeps the focus. Matching is fuzzy and case- and diacritic-insensitive
(`lib/text-match.ts`: "uvod" finds "Úvod"); a section number ("2.3") goes to that section first.
With an empty box, go-to lists the sections visited lately and commands the ones run lately
(`features/commands/recents.ts`, kept in `localStorage` only). A refused command says why in its row
and Enter on it does nothing; a command with a choice (Theme, Export - the format whose card takes the
focus -, Citation style, Switch project) asks for it in a second step, Backspace in its empty box
goes back. Commands come from the app (new project, theme, go to projects, sign out), the open
project (start or queue a run, run history, sources, export, citation style, settings, switch
project, account), the studio (hide or show the outline and the right pane) and the outline (the
selected section's menu, undo, redo, add chapter), and the open section (issue #289): switch between
Write and Source, the Write view's formatting (bold, italic, code, link, paragraph and headings,
lists, quote, undo, redo - the same commands its keys run, by id: `editorCommands` in
`wysiwyg/plugins.ts`, reached through the editor handle's `run`, so nothing imports the editor chunk),
insert citation, insert figure or figure reference, comment on the selection and prompt the copilot
about it (registered by the selection layer), prompt the copilot about the section, proofread,
Chapter options, save, copy and download the section. Formatting is refused, with the reason, in the
Source view or where the Write view cannot be edited. Enter on a row of the shortcut list runs its
command where one is registered. Going to a section is a navigation like any
other: the unsaved-edits prompt applies as before.

### The search field in the header

The middle of the header, on the hub and in a project, holds a search field (issue #304,
`features/commands/command-field.tsx`): a button dressed as a search box (an icon, "Search", the
`Ctrl+P` / `⌘P` hint), named "Search" and announced as opening a dialog. A click, Enter, or a character
typed on it opens the palette, the character going into its box. The palette opens under the field
(the same centre, at least its width) whatever opened it, so there is one palette in one place. The
field takes the room left between the title and the actions and, below about 8 rem of it, becomes an
icon button with the same name (a container query), before anything else in the header has to give.
Where a paper is shown it shares the paper's horizontal centre (issue #306, published by the
manuscript from `features/commands/paper-center.ts`), kept within that room; elsewhere it is centred.

What it opens is the palette's box without a prefix, which is also what `Ctrl+P` opens: one box for
everything. Empty: the ways in (Search in the book, Commands, Keyboard shortcuts, with their keys)
and the sections visited lately (on the hub, the projects); typed: the sections by title, the
projects (below), the commands by name (fuzzy), and from three characters the hits in the book's
text (words and phrases), in that order, each kind capped (five; projects three in a project, eight
on the hub) with a "Show all" row that lists the rest of the sections or projects in place, or
switches to the commands (`>`) or the search (`%`). The go-to group stays first so `Ctrl+P` users
find what they found before; sections, commands and text together take about 3 ms a query on a book
of 140 sections of 13 kB (`book-search.test.ts`). The prefixes and the other keys work as before.

Projects (`rankProjects` in `palette-items.ts`, issue #427) are found by the title, fuzzily, and
those come first; then, as listed (newest first), the projects with every word of the query in the
title (fuzzily too), the subtitle, topic, an author or the owner's name (as plain substrings); case
and accents aside throughout ("novakova" finds "Nováková"). A project row has the owner's name as
its second line (the matched words marked in both lines), so two projects of a similar title can be
told apart; "Show all" lists every match. The hub has no filter of its own: the header's search is
the one search on every screen, and on the hub it lists the matching projects in its dropdown rather
than narrowing the cards (as everywhere else; the palette has no mode that filters a page in place).

### Search in the book

`Ctrl+Shift+F` (⇧⌘F), `%` in the palette, or its "Search in the book" command searches the text of
every section of the open book (issue #291; the Source view's own `Ctrl+F` still searches the open
section). Words and phrases as typed, case- and accent-insensitive, never fuzzy: a hit starts at the
beginning of a word and may end inside one ("konsens" finds "konsensu"), the words of a phrase may be
split by any whitespace, three characters at least (`features/commands/book-search.ts`). Each result
shows the section's number and title over a one-line snippet with the hit marked, three per section
and a hundred in all; Enter goes to the section and selects the hit, scrolled into view, in the
current view (`reveal-store.ts`, taken by `ManuscriptSheet`; a Write view that cannot be edited there
- LaTeX, a section with sub-sections, read-only - shows it in the Source view). It runs in the
browser over the outline already loaded (each section's `contentMarkdown`), folded once per section
text and searched as typed: a book of 140 sections of 13 kB is folded in about 8 ms and
searched in under 3 ms a query (measured in `book-search.test.ts`). A result has the shape the
semantic search of #292 answers with (section, offsets into `contentMarkdown`, snippet, `match`).
The server's passages (`POST /projects/{id}/search`, issue #292: found by their words in any
inflected form and by meaning) join the same list after the exact hits once typing has paused for
300 ms (`api/queries/search.ts`; typing again cancels the request in flight; in the combined view
only while its few rows of hits can show them, i.e. under five exact hits),
leaving out a passage that holds one of the exact hits (`mergeHits`). An answer is tied to the book's
text as loaded here (its key carries the sections' newest `updatedAt`; the previous answer stays on
screen while a new one loads), and a passage whose text here does not start with the server's
snippet (letters and digits compared) is left out, so offsets are never applied to other text. A passage found by meaning is marked with the sparkles icon (its accessible name ends in
"found by meaning"), any other hit with the text-search icon, the query's words marked in the
snippet. When the server found nothing it answers with the closest passages as weak matches
(`match: weak`): they are listed only in the search mode and only where the list would otherwise be
empty (in the combined view a command's name typed there would pull in unrelated passages), with a
dashed-circle icon, muted text, no words marked and an accessible name ending in "weak match"; Enter
opens them like any passage. No other label, and nothing says whether the server answered, failed, is still indexing or
has no key (the exact hits are there either way). Enter on a passage looks for its text in the
section as the editor has it (`locatePassage`), selects it and keeps its start in view while the
section lays out (`controller.select`). The same accent-
insensitive matcher (`lib/text-match.ts`) now filters the outline, the palette's projects and the citation
picker ("uvod" finds "Úvod").

### Which combinations reach the page

Where a browser or the operating system keeps a key for itself, the page never sees it, whatever it
does. None of the rows below was measured by pressing real keys: automated Chromium (Playwright)
sends key events straight to the page, past the browser's own shortcuts, so it cannot show which
are kept; the rows are from the browsers' documentation and source (Chromium's reserved commands,
Firefox's `reserved="true"` keys), Microsoft's and Apple's shortcut lists, and the Czech layouts
(Windows KBDCZ; Linux xkb `cz`, where AltGr is a key of its own). The page side (which event a
layout produces, what a binding matches) is pinned by unit tests. ⌘ replaces Ctrl on a Mac.

| Keys | Chromium (Chrome, Edge) | Firefox | Safari / macOS | Windows, Czech layout | Use |
| --- | --- | --- | --- | --- | --- |
| Ctrl+N, Ctrl+T, Ctrl+W, Ctrl+Shift+N/T/W, Ctrl+Tab, Ctrl+PageUp/PageDown | kept (reserved) | kept (reserved) | kept | - | never |
| Ctrl+Shift+P | free | **kept**: new private window (reserved, Windows, Linux and macOS) | free | free | commands; Firefox: F1, or Ctrl+P and `>` |
| Ctrl+P | print, page may take it | print, page may take it | print, page may take it | free | go-to |
| F1 | help, page may take it | page may take it | a Mac's F1 is brightness unless Fn is held | free | commands, secondary |
| Ctrl+Shift+F | free | free | free | free | search in the book |
| Ctrl+Shift+0 .. Ctrl+Shift+6 | free | free | **kept by macOS**: ⌘⇧3, ⌘⇧4, ⌘⇧5 take screenshots (⌘⇧6 on a Touch Bar Mac) | Shift on the digit row types the digits; Ctrl+Shift+0 can be taken by Windows' input-language hotkey where that is set | headings on Windows and Linux; ⌘⌥0..6 on a Mac |
| Ctrl+Shift+7 .. Ctrl+Shift+9 | free | free | free | free (as above) | lists, quote (already) |
| Ctrl+Alt+0 .. Ctrl+Alt+9 | free | free | ⌘⌥ digit free | **AltGr types** `~ ˇ ^ ˘ ° ˛`, `` ` ``, `˙ ´ ˝` (dead keys): the shortcut cannot fire (it must not take the character) | secondary only |
| Ctrl+Alt+K | free | free; ⌘⌥K on a Mac opens the web console | ⌘⌥K: Firefox's console | **AltGr types `ł`** | secondary only |
| Ctrl+Alt+M | free | free | **⌘⌥M minimises all the app's windows** (macOS) | AltGr types on M where the layout has a character there; TanStack Hotkeys then lets it through (an AltGr press is not Ctrl+Alt to it) | move |
| Ctrl+Alt+P | free | free | free | AltGr layer of P | move |
| Ctrl+Alt+T, Ctrl+Alt+arrows, Ctrl+Alt+L, Ctrl+Alt+Del | Linux desktops (terminal, workspaces, lock), Windows | | | | never |
| Ctrl+Shift+U | **kept on Linux** (GTK/IBus Unicode entry) | same | free | free | never |
| Ctrl+1 .. Ctrl+9 | switch tabs | switch tabs | ⌘1..9 switch tabs | the unshifted digit row types `+ ě š č ř ž ý á í é`: Ctrl+1 (`+`) zooms the page | never |
| Ctrl+ a symbol (`\ [ ] / ;`) | | | | the symbols need AltGr or Shift on Czech | never |
| Ctrl+Shift+K | free | web console (developer tools) | free | free | avoid |
| Ctrl+Shift+I, J, C | developer tools | developer tools | free | free | never |
| Ctrl+Shift+M | profile menu, page may take it | responsive design (developer tools) | free | free | possible |
| Ctrl+Shift+L, Ctrl+Shift+Space, Ctrl+Shift+Enter | free | free | free | free | possible |
| Ctrl+B, I, E, K, S, Z, Y, Ctrl+Shift+Z | browser actions the page may take (bookmarks, page info, search, save) | same | same | Czech QWERTZ swaps Z and Y: matched by the character, Ctrl+Z is undo on both | as today |

What follows (#290): no default on Ctrl+Alt (AltGr on Windows; `bindings.test.ts` fails on one),
the old Ctrl+Alt keys stay as secondary keys (a character AltGr types never fires them). The palette
opens with Ctrl+Shift+P, Ctrl+P and F1 (#288); since Ctrl+P is free everywhere it needs no other key
(in Firefox, Ctrl+P then `>` reaches the commands). The moved defaults, each checked against the
browsers (table above), the Write view's keymap and the Source view's CodeMirror keymaps (which take
Ctrl+Shift+K to delete a line and Ctrl+Shift+L to select every match):

| Shortcut | Windows, Linux | macOS | Secondary |
| --- | --- | --- | --- |
| Paragraph, heading 1..6 | Ctrl+Shift+0..6 (Windows can keep Ctrl+Shift+0 for its input-language hotkey where two layouts are installed; the heading's own key again also gives the paragraph back) | ⌘⌥0..6 (⌘⇧3/4/5 are screenshots) | Ctrl+Alt+0..6 |
| Insert citation | Ctrl+Shift+B (B for bibliography; K is the Source view's delete line and Firefox's console, C the browsers' element picker) | ⇧⌘B | Ctrl+Alt+K / ⌥⌘K |
| Comment on the selection | Ctrl+Shift+M (Chrome's profile menu, which a page may take; Firefox's responsive design view uses it too, so Ctrl+Alt+M stays) | ⇧⌘M | Ctrl+Alt+M, Ctrl+⌥M / ⌥⌘M |
| Prompt the copilot | Ctrl+Shift+Space (free everywhere; Ctrl+Shift+P is the palette) | ⇧⌘Space | Ctrl+Alt+P, Ctrl+⌥P / ⌥⌘P |

### The shortcut list

`?` in the palette, or its "Keyboard shortcuts" command, lists every key of the table - the editors'
too, whether or not they are commands yet - grouped by where it works (Anywhere, Outline, Write view,
Source view, Selected text in either view, Comment and prompt boxes), each with all its keys in the platform's
notation (the default first). Typing filters by name, place or key (spelled out too: "cmd shift" finds ⇧⌘B); Enter runs the shortcut's command
where one is registered (`shortcutGroups` in `palette-items.ts`).

## State ownership

Three places own state, and nothing is copied between them:

| Owner | Holds | Examples |
| --- | --- | --- |
| TanStack Query (`src/api/queries/*`) | Server state — anything that came from the API. | Projects, sources, outline nodes, runs, files. Cache invalidation is hierarchical (`src/api/queries/keys.ts`), so mutating a project cascades to its sources/outline/runs. |
| Route search params (`routes/p.$projectId.tsx`'s `ProjectSearch`) | Shareable/URL state. | The selected outline node (`?node=`) — refreshing or sharing the URL preserves it. |
| `src/stores/ui-store.ts` (Zustand) | Client-only UI state that isn't server data or shareable. | Outline/margin pane visibility and width (`outlineOpen`, `marginOpen`, `outlineWidth`), which modal (if any) is open. Pane visibility/width persist to `localStorage`; the open modal always resets to closed on reload. |

Theme is a fourth, separate case: `next-themes` (`app/providers.tsx`) owns
it entirely — it applies/removes the `dark` class, resolves `system` against
the OS preference, and persists the choice — specifically so `sonner`'s
`Toaster` (which reads theme via `next-themes`' own `useTheme()`) stays in
sync without the UI store needing to know about it.

Auth is a fifth: the session itself is an httpOnly cookie the browser
manages, invisible to JS. `src/auth/session.ts`'s `Session` type is just the
shape `GET /auth/me` returns, cached like any other query; `requireAuth`
(`src/auth/require-auth.ts`) is a route `beforeLoad` that ensures that query
resolves before rendering a protected route. A sign-in starts from an empty
query cache and signing out empties it (`useLoginMutation`, `signOut`), so an
account never sees what another account loaded on the same browser.

**What the signed-in user may do in a project** (issue #341) is the project's
`myRole` and `can` from the API (`api/application/access.py` decides them;
the app never re-derives them from the role). `ProjectAccessProvider`
(`features/projects/project-access-provider.tsx`) wraps the studio at
`routes/p.$projectId.tsx`; components read `useProjectAccess()`
(`features/projects/access.ts`). Outside a project, and in component tests that
render part of the studio alone, the default is the owner's access. The rule:
a surface control the role can never use is not shown; a palette command stays
listed and is refused with `notAllowedReason(role)`. A non-owner sees their
role as an icon by the project title (Pencil editor, MessageSquare reviewer,
Eye reader).

| Area | Reviewer | Reader |
| --- | --- | --- |
| Header | Run, Settings, language hidden; a running run shows as a status badge | Same |
| Sources dialog | Browse, copy a citation; no upload, selection, record editing, detach, figure captions or exclusion | Same |
| Export | Download what is built; LaTeX/PDF builds disabled (a build is a run) | Same |
| Runs | No cancel, resume or "Regenerate again" | Same |
| Outline | Navigate, filter, collapse; no menus, moves, renames, page edits, import, add, undo | Same |
| Editor | Read-only Write and Source, no save badge, lock, chapter options or figure insert; Copilot (revise only - rewrite is refused with the reason) and Proofread | Copilot and Proofread hidden |
| Margin | Comment and reply; resolve only own threads; Fix with Copilot / Send to Copilot; no Dismiss on reviewer issues; own suggestions withdrawn, others' not accepted | Read only |
| Selection toolbar | Comment, Prompt… | Hidden |

**Hub and members.** The projects hub lists one's own projects, then "Shared
with me" (sections only when there are both; a shared card shows the role
icon), and their count; it is searched from the header (see "The search field
in the header"), not filtered in place. A card's menu offers Duplicate with
`can.duplicate`, Delete with `can.delete`, and Leave (with a confirm) to a non-owner. The header's Users
button (and the palette's "Members") opens `MembersDialog`
(`features/projects/components/members-dialog.tsx`, `api/queries/members.ts`):
every member sees the owner (a filled crown) and the members; the owner brings
people in by e-mail with a role, changes roles, hands the project over (crown
button, confirm; the owner becomes an editor) and removes members; anyone else
leaves from their own row and lands on the hub. Where the deployment uses invite
links (`invitesEnabled`, issue #348, the default) the form's link button makes
one: the link (`<origin>/app/join#<token>`, `components/one-time-link.tsx`, copy
button) is shown once under the form, and the pending invites follow the members
(a dashed clock, the e-mail, until when, the role icon, revoke). Where invites
are limited to some domains (`inviteDomains`, issue #355) the placeholder names
the first one and an address outside them is refused under the field before
anything is sent (`lib/email-domains.ts` mirrors the API's rule). Otherwise the
form adds an existing account directly (a refusal - no such account, already a
member - is said under the field).

**One-time links and accounts (issue #348).** `routes/join.tsx` is the public end
of a link: it takes the token from the fragment, clears it from the address bar
(keeping it in `sessionStorage` across a sign-in) and asks `/join/lookup` what
it is for. A password link asks for a password; an invite for an e-mail without
an account asks for a name and a password and lands in the project; one for an
existing account asks its holder to sign in as that account (or to sign out
first when another account is signed in), comes back and joins. The token is kept
in `sessionStorage` only for that trip and removed when read back, when the link
turns out dead, or on joining. An unusable link says so in one line; a refused or
failed look-up (the sign-in limit, the network) says that instead, with a retry. `/join` is exempt from the client's
"a 401 means the session died" redirect, and that redirect never carries a
fragment. Administrators (`isAdmin`) get `routes/accounts.tsx` (hub header icon,
the account menu, the palette's "Accounts"): create an account (its
password link shown once), search, a new password link per account, and a switch
that deactivates (with a confirm) or reactivates - never one's own. Markers per
account: administrator, has their own LLM key, projects owned. A sign-in refused
by nginx's limit (`Retry-After: 60`) is reported at once instead of retried.

**Access requests (issue #355).** The accounts screen shows a section of requests for an account
from the public page (`features/accounts/components/access-requests-section.tsx`) when there are
any: a New / All toggle, each request's initials, name, address, note (plain text, two lines,
the whole in its tooltip) and when it came; approve (the account and its one-time link, shown at
the top like "create account" does; an address that has an account by then is approved with it and
a toast says so), dismiss, and delete (a confirm; not for approved ones) - one at a time or every
new (or new and dismissed) request shown at once, for a flood. Decided requests are
dimmed with an approved or dismissed icon. The hub's Accounts button and the studio's Accounts
menu item carry the count of new requests (`features/accounts/new-access-requests.ts`) in their
accessible name and a small number - the `accessRequests` of the notifications poll, so it never
disagrees with the bell, whose count includes them.

**How the text came to be (issue #384).** The Export dialog's header has a scroll icon that opens
`features/provenance/provenance-dialog.tsx`: the statement an export closes with, exactly as it
will read and in the book's language (its last line, the authors' responsibility for the content,
in every variant), with an "In exports" switch (`project.aiStatement`; owner
and editors), then every section with text: an origin icon (drafted by the system, written by
people, from before the record), the newest draft's model, who started the run and when, review
rounds that changed it out of all, the sources it cites, who changed it since, accepted assistant
suggestions (who accepted, who asked) and who commented - icons with their names in tooltips. The
section History dialog shows the same facts for its section above the versions
(`section-record.tsx`). The Markdown card carries the statement once a rebuild (an export run)
has made a Markdown file with the switch on.

**Notifications (issue #383).** A bell in both headers (`features/notifications/notifications-bell.tsx`)
with the unread count (`GET /notifications/unread`, polled once a minute while the tab is visible
and on focus; the count is in its accessible name, "Notifications, 3 unread"). It opens a list,
newest first: per line the kind's icon (its name in the tooltip and for screen readers), the names
it is about (who, which section, which project), a comment's first words, how many comments one
line stands for, and when; unread lines are bold on a tint. A line opens what it is about (the
section, the run, the project, the accounts screen) and marks itself read; the dot at its end
marks it read or unread; the header's double check marks all read. A request for an account has
no dot: it stays unread until it is decided. A "removed from the project" line names the title it
had then and leads nowhere. A finished run tells whoever started it only when they plausibly
walked away (issue #410, `api/application/notifications.py:notifies_starter`): a failed run always,
a generation or regenerate run always, an export, citation check or outline proposal only when it
took two minutes or more from the click to its end (`WATCHED_RUN_S`; a Word export or a short check
ends while its dialog is still open). A cancelled run tells nobody.

A `403 role_forbidden` from any request (the role changed meanwhile) refetches
the projects, so the controls follow the role the server now holds; a removed
member's next project load renders the not-found view.

## Run streaming

`src/api/sse.ts`'s `subscribeRunEvents` opens an SSE connection to a run's
event stream and falls back to polling (`GET` the events endpoint plus the
run itself every `pollIntervalMs`, default 2000ms) after repeated connection
errors — the run detail route and any other consumer of `useRunStream`
(`features/runs/hooks/use-run-stream.ts`) don't need to know which
transport is currently active. On every `section` event (issue #129), not
only the terminal `done`, it records the section's `nodeKey` (for the
outline's per-node "still generating" spinners) and invalidates the run's
artifacts and the project's outline/detail queries, so newly-uploaded
sections and their content show up live while the run is still in progress
instead of only once it finishes; `done` additionally invalidates
sources/project and shows a `sonner` toast summarizing the outcome
(succeeded/failed/cancelled). A failed run's toast shows the API's
user-facing `error` (for an LLM endpoint failure, "Generation with model X
failed: <reason>. <hint>.") with "Check the run details for the full
error." as its description and a longer display time; the run detail page
(`routes/p.$projectId.runs.$runId.tsx`) shows the same message with the
CLI's original exception text (`errorDetail`, when the API rewrote the
message) collapsed underneath as "Original error".

**Suggestion streaming.** A revision (issue #182 phase 4) has its own stream,
`subscribeSuggestionEvents` in the same file: `GET /suggestions/{id}/events/stream`
(`progress` events, then one terminal `done` / `failed` / `cancelled`). The browser's own
`EventSource` reconnects with `Last-Event-ID` after an error (events already seen are dropped by
`seq`); after two errors in a row, or a connection the browser gave up on, the stream is abandoned
and the suggestion row is polled (`GET /comments/{id}`) until it leaves `running`, so a proxy that
kills event streams only costs the live stage line. The stream is read-only (the progress events are
persisted by the API, so any replica serves it); the terminal event carries the finished suggestion.

## Known limitations

- **No token-level streaming of generated content** — a section's status
  moves through `queued → drafting → compiled` (or `review-ready`) via run
  events, but the text itself only appears once the CLI has written the
  section file; there's no incremental token stream into the editor.
- **No arXiv or URL ingest** — sources are files (a BibTeX entry fills a
  record in the record dialog, a reference library is imported from the Sources
  dialog). The disabled "arXiv import / BibTeX / Web URL" tabs that stood for
  them were removed (issue #385: they failed contrast and promised nothing).
- **No self-service signup or password reset** — accounts are seeded and
  rotated entirely through `api/scripts/users.py` (issue #96); there's
  deliberately no such flow in the UI.
- **`app/_reference/`, the AI-Studio-exported mock UI this rewrite used as a
  layout/styling reference, is gone** (deleted by issue #23) — if older
  comments or PRs mention it, treat them as historical.

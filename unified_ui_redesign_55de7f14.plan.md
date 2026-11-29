---
name: Unified UI Redesign
overview: Replace the two competing stylesheets with one token-based design system and a small set of shared components, rebuild the header and sidebar, and move every catalog and Studio page onto them. Routes, workflows, API calls and labels stay the same.
todos:
  - id: tokens-base
    content: Add lucide-react; create src/styles (tokens, base, components, layout, features) and point existing rules at the tokens so catalog and Studio converge immediately
    status: pending
  - id: primitives
    content: "Build src/ui components: Button/IconButton/Link, Badge with statusTone, Card/ListRow/Metric, Page/PageHeader, Tabs/TabNav, DataTable, Disclosure, Field/Toolbar/SaveBar, Alert/EmptyState/LoadState, Toast, icons"
    status: pending
  - id: dialogs
    content: Build Dialog on native <dialog> with useDialogs(); mount the provider in main.tsx; replace Modal and all 10 window.prompt/confirm calls
    status: pending
  - id: shell
    content: "Rebuild the shell: src/shell/Sidebar.tsx (grouped nav, datasets, LLM status, mobile drawer), src/shell/Header.tsx (four clusters), restyled side panel and search; reduce App.tsx to composition"
    status: pending
  - id: catalog-pages
    content: Migrate Home, DatasetEditor, DomainPage, Verify, ChangeSets, IssuesPage, Technical, ModelView, RelationshipDialog, VocabEditor and usage.tsx to the shared components
    status: pending
  - id: studio-pages
    content: Migrate Studio, Session, Import, ObjectEditor, DefinitionForm, SqlTools, Dependencies and shared.tsx; delete studio.css and styles.css
    status: pending
  - id: guardrails
    content: "Add scripts/check-styles.mjs to the build and e2e/shell.spec.ts (routes at 1440 and 390: no errors, no overflow, contrast)"
    status: pending
  - id: docs-verify
    content: Update apps/catalog/README.md and docs/workspace.md; run UI build, Playwright specs (existing ones unmodified) and tools/check.py; review screenshots of every route at both widths
    status: pending
isProject: false
---

# Unified UI design system and app shell

## Goal

One visual language across the catalog pages and Knowledge Studio, a shell with clear hierarchy, and no browser prompts. Plain CSS, no framework; the only new dependency is `lucide-react` for icons.

## 1. Tokens and base styles

A new folder `apps/catalog/ui/src/styles/`, imported from [apps/catalog/ui/src/main.tsx](apps/catalog/ui/src/main.tsx), replaces [apps/catalog/ui/src/styles.css](apps/catalog/ui/src/styles.css) and [apps/catalog/ui/src/studio/studio.css](apps/catalog/ui/src/studio/studio.css). Both old files are deleted at the end.

- `tokens.css`: the only file allowed to contain raw colours and sizes.
- `base.css`: reset, typography, form controls, one `:focus-visible` ring.
- `components.css`: the classes behind the components in section 2.
- `layout.css`: app shell, page widths, stack, cluster and split helpers.
- `features.css`: catalog-specific blocks (proposal, finding, SQL and diff blocks, conflict view, assistant thread, React Flow nodes), rewritten against tokens.

```css
:root {
  --bg: #f7f8fa; --surface: #fff; --surface-subtle: #f1f3f6;
  --border: #e2e5ea; --border-strong: #c9ced6;
  --text: #171c26; --text-muted: #525c6c;   /* both AA on --bg and --surface */
  --accent: #2459c6; --accent-hover: #1d4aa8; --accent-soft: #e9f0fd;
  /* success, warning, danger, draft: each has -fg, -soft and -border */
  --text-xs: 12px; --text-sm: 13px; --text-md: 14px; --text-lg: 16px; --text-xl: 20px; --text-2xl: 24px;
  --space-1: 4px; --space-2: 8px; --space-3: 12px; --space-4: 16px; --space-6: 24px; --space-8: 32px;
  --radius-sm: 4px; --radius-md: 6px; --radius-lg: 10px;
  --control-h: 32px; --control-h-sm: 28px;
}
```

- This takes the CSS from 66 hex colours, 12 font sizes and 6 radii to one palette, 6 sizes and 3 radii.
- Fonts use the system UI stack. Today's CSS names Inter but never loads it.

## 2. Shared components in `apps/catalog/ui/src/ui/`

Each one replaces a pair of look-alikes that exist today.

- `Button`, `IconButton`, `Link`: replace `.btn`, `.btn.small`, `.link` and about 20 `<a onClick>` elements with no `href`. Navigation becomes real hash links; actions become buttons.
- `Badge`: one status pill with tones neutral, success, warning, danger and draft. Replaces `Badge`, Studio's `Status` dot and `.tag`. A single `statusTone()` map covers certification, proposal, session and pass/fail states.
- `Card`, `ListRow`, `Metric`: replace `.card`, `.studio-panel`, `.list-row`, `.studio-list-row`, `.studio-metrics`.
- `Page`, `PageHeader`: one page container (1200px default, plus `wide` and `full`) and one header with back link, `h1` title, meta and actions. Replaces `.page`, `.studio`, `.ds-header`, `.toolbar`, `.studio-landing-head`.
- `Tabs`, `TabNav`: one tab style for dataset tabs, change set review tabs, the side panel and the Studio stage navigation.
- `DataTable`: one table style with `dense` and `editable` variants. Replaces `.grid`, `.studio-table` and `Grid`.
- `Disclosure`: button-based. Replaces `Collapsible`, `Advanced` and raw `<details>`.
- `Field`, `Toolbar`, `SaveBar`: one form layout. Replaces `.form`, `.studio-form`, `.studio-toolbar`, `.savebar`.
- `Alert`, `EmptyState`, `LoadState`: replace `.studio-alert`, `.err-box`, `.warn-box`, `.ok-box`, `.studio-empty`, Studio's `Load` and the bare "Loading…" strings.
- `Dialog` on the native `<dialog>` element, with a `useDialogs()` hook, and a restyled `Toast`.
- `icons.ts`: the lucide icons in use, replacing the Unicode glyphs (✕ ▸ ✓ ✗ ⟳ and the emoji).

Domain components (`CertBadges`, `ProposalCard`, `ConflictView`, `AnswerForm`, `SqlView`) stay in [apps/catalog/ui/src/components.tsx](apps/catalog/ui/src/components.tsx) and are rebuilt from these.

```tsx
const { confirm, prompt } = useDialogs();
const reason = await prompt({ title: "Reject proposal", label: "Reason", multiline: true });
if (reason === null) return;
```

This replaces all 10 `window.prompt` and `window.confirm` calls (new change set, new domain, reject reason, counterexample question, close question, field rename, request changes, publish waiver, reset, cancel session). The provider mounts in `main.tsx` above `AppProvider`, because `createDomain` in [apps/catalog/ui/src/state.tsx](apps/catalog/ui/src/state.tsx) needs it.

## 3. App shell

```text
+--------------+---------------------------------------------------------------------+
| Brand        | Domain v | Change set v  Review  + |  Search…  | Assistant | User v  |
+--------------+----------------------------------------------+----------------------+
| WORKSPACE    | PageHeader: back, title, meta, actions       | Assistant | Inspector|
|  Home        |                                              |                      |
|  Knowledge…  | Page content                                 |                      |
| MODEL        |                                              |                      |
|  Domain & …  |                                              |                      |
|  Model view  |                                              |                      |
|  Datasets    |                                              |                      |
|    Licenses  |                                              |                      |
| QUALITY      |                                              |                      |
|  Verify / ask|                                              |                      |
|  Change sets |                                              |                      |
|  Issues    2 |                                              |                      |
| SOURCES      |                                              |                      |
|  Technical…  |                                              |                      |
| LLM status   |                                              |                      |
+--------------+----------------------------------------------+----------------------+
```

- **Sidebar** (new `src/shell/Sidebar.tsx`): brand, four labelled groups with icons, the dataset list as real links with the draft dot, the issue count, and LLM status in the footer. Below 900px it becomes a drawer behind a menu button.
- **Header** (new `src/shell/Header.tsx`): four clusters instead of ten loose controls.
  - Domain select.
  - Change set control, which takes the draft colour and shows the pending count when a draft is active, with Review and a "New change set" icon button that opens a dialog.
  - Search, restyled with the same behaviour.
  - Assistant toggle and persona select, with the read-only badge beside it.
- **Side panel** ([apps/catalog/ui/src/panels.tsx](apps/catalog/ui/src/panels.tsx)): same behaviour, restyled tabs, thread and composer.
- [apps/catalog/ui/src/App.tsx](apps/catalog/ui/src/App.tsx) shrinks to composition and routing.

The four header controls that the docs walk through (Domain, change set with Review, Assistant, persona) stay in the header, so existing walkthroughs remain accurate.

## 4. Page migration

Catalog pages:

- [Home.tsx](apps/catalog/ui/src/pages/Home.tsx): attention banners first, then questions for me as the primary column beside change sets, issues and verified examples. Model checks, model usage and assistant outcomes go full width below. The demo walkthrough moves into a closed disclosure.
- [DatasetEditor.tsx](apps/catalog/ui/src/pages/DatasetEditor.tsx): `PageHeader` with certification badges; the run-on metadata sentence becomes a labelled row (row meaning, identity, source, domain, owner); the Fields grid uses the editable `DataTable`.
- [ChangeSets.tsx](apps/catalog/ui/src/pages/ChangeSets.tsx): review header with a checks row and one action group, Publish as the primary.
- [Verify.tsx](apps/catalog/ui/src/pages/Verify.tsx): question bar, example chips, interpretation and result cards.
- [ModelView.tsx](apps/catalog/ui/src/pages/ModelView.tsx): tokenised nodes and a visible legend instead of a hover-only title.
- `DomainPage`, `IssuesPage`, `Technical`, `RelationshipDialog`, `VocabEditor` and `usage.tsx` adopt the same components.

Studio pages ([Studio.tsx](apps/catalog/ui/src/studio/Studio.tsx), [Session.tsx](apps/catalog/ui/src/studio/Session.tsx), `Import`, `ObjectEditor`, `DefinitionForm`, `SqlTools`, `Dependencies`, `shared`) move onto the same components, after which `studio.css` is deleted.

## 5. Behaviour that must not change

The existing specs [studio.spec.ts](apps/catalog/ui/e2e/studio.spec.ts) and [token-usage.spec.ts](apps/catalog/ui/e2e/token-usage.spec.ts) must pass unmodified. That fixes these constraints:

- Selects stay native and styled; the tests drive them with `selectOption`, including `.user-select`.
- The top bar stays a `<header>` banner with a button named "Assistant" and `#assistant-toggle`.
- The hooks `.studio`, `.decision-card` and `.finding` stay, as do link, button and heading text and the `aria-label`s on the side panel, conversation log, stage navigation and decision queue.
- Label accessible names stay exact. Hint text moves out of `<label>` into `aria-describedby`.
- Verify's question form keeps exactly one button; Findings and Validate each render one table.
- All text tokens meet WCAG AA, so the axe check on `.studio` keeps passing with zero violations.

## 6. Guardrails and verification

- `apps/catalog/ui/scripts/check-styles.mjs` (no dependencies), run by `npm run build`, fails on hex colours or px font sizes outside `tokens.css`. This is what stops a second design system growing back.
- New `apps/catalog/ui/e2e/shell.spec.ts` visits each top-level route at 1440 and 390 wide and asserts no page errors, no horizontal overflow and passing colour contrast.
- Docs: a UI section in [apps/catalog/README.md](apps/catalog/README.md) covering tokens, components and the two rules above; [docs/workspace.md](docs/workspace.md) gains the style check.
- Run `npm --prefix apps/catalog/ui run build`, `npm --prefix apps/catalog/ui run test:studio` and `uv run tools/check.py`, then review screenshots of every route at both widths against the `studio_demo.py` server.

## Not in this pass

- Dark theme. Components use only semantic tokens, so it can be added later as a second token block.
- Navigation, workflow or API changes.
- Custom select or combobox widgets, a CSS framework, web fonts.

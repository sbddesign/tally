---
name: tally
description: A well-made personal-finance app whose every figure opens onto the hledger truth beneath it.
colors:
  # Light theme (the :root values). Dark-theme counterparts carry a -dark suffix and are applied under
  # prefers-color-scheme: dark; there is no manual toggle. Source: static/tally.css.
  canvas: "#f3f5f3"
  surface: "#ffffff"
  surface-2: "#eaeeeb"
  surface-3: "#dfe5e1"
  ink: "#15201a"
  ink-2: "#536059"
  ink-3: "#5f6c66"
  line: "#e1e6e2"
  line-strong: "#c7cfca"
  accent: "#157a5b"
  accent-hover: "#0f6449"
  accent-ink: "#ffffff"
  accent-soft: "#dff1e8"
  pos: "#157a5b"
  warn: "#8f5400"
  warn-soft: "#fff1d6"
  bad: "#b3261e"
  bad-soft: "#fbe7e5"
  info: "#2b5fb3"
  info-soft: "#e3ebf9"
  focus: "#1f8f6a"
  backdrop: "rgba(12, 20, 16, 0.45)"
  cat-green: "#2a9d6b"
  cat-orange: "#e0762b"
  cat-blue: "#3b78d8"
  cat-teal: "#1c9c9c"
  cat-indigo: "#5a5bd4"
  cat-purple: "#8d56d0"
  cat-pink: "#d24f95"
  cat-sky: "#2f9bd3"
  cat-amber: "#d39a12"
  cat-cyan: "#1fa0c0"
  cat-rose: "#dd5868"
  cat-lime: "#86b136"
  cat-slate: "#7a8893"
  cat-transfer: "#8a96a0"
  cat-none: "#b5bdb8"
  canvas-dark: "#0f1311"
  surface-dark: "#171c19"
  surface-2-dark: "#1f2622"
  surface-3-dark: "#29312c"
  ink-dark: "#e9ede9"
  ink-2-dark: "#b0b8b3"
  ink-3-dark: "#8a958f"
  line-dark: "#252c28"
  line-strong-dark: "#38423c"
  accent-dark: "#4fc79a"
  accent-hover-dark: "#6fd6ae"
  accent-ink-dark: "#0a1b13"
  accent-soft-dark: "#173627"
  pos-dark: "#5fcf9f"
  warn-dark: "#f1b75c"
  warn-soft-dark: "#3a2a10"
  bad-dark: "#ff8d83"
  bad-soft-dark: "#3d1a17"
  info-dark: "#8fb5f3"
  info-soft-dark: "#1b2b47"
  focus-dark: "#5fd4a8"
  backdrop-dark: "rgba(0, 0, 0, 0.6)"
  cat-green-dark: "#4fbf8a"
  cat-orange-dark: "#f0904a"
  cat-blue-dark: "#6b9cf0"
  cat-teal-dark: "#3fbcbc"
  cat-indigo-dark: "#8a8af2"
  cat-purple-dark: "#ad7ee8"
  cat-pink-dark: "#ea78b4"
  cat-sky-dark: "#5db8e8"
  cat-amber-dark: "#e8b33a"
  cat-cyan-dark: "#45bcdc"
  cat-rose-dark: "#f07a88"
  cat-lime-dark: "#a5cd5a"
  cat-slate-dark: "#94a1ab"
  cat-transfer-dark: "#8e9aa4"
  cat-none-dark: "#5b655f"
typography:
  display:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "2.1rem"
    fontWeight: 700
    lineHeight: 1.2
    letterSpacing: "-0.03em"
    fontVariation: "tabular-nums lining-nums"
  headline:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "1.75rem"
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: "-0.025em"
  title:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "1.05rem"
    fontWeight: 650
    lineHeight: 1.5
    letterSpacing: "-0.01em"
  body:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "normal"
  row:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "0.95rem"
    fontWeight: 600
    lineHeight: 1.5
    letterSpacing: "normal"
  meta:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "0.82rem"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "normal"
  label:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "0.8rem"
    fontWeight: 500
    lineHeight: 1.5
    letterSpacing: "0.01em"
  badge:
    fontFamily: "Figtree, system-ui, -apple-system, Segoe UI, Roboto, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 600
    lineHeight: 1.5
    letterSpacing: "0.02em"
  path:
    fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"
    fontSize: "0.8rem"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "normal"
rounded:
  focus: "6px"
  cell: "8px"
  control: "10px"
  md: "12px"
  lg: "16px"
  sheet: "20px"
  pill: "999px"
spacing:
  "2xs": "4px"
  xs: "8px"
  sm: "12px"
  md: "16px"
  lg: "20px"
  xl: "28px"
  "2xl": "32px"
  "3xl": "40px"
components:
  button:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink}"
    typography: "{typography.row}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 14px"
  button-hover:
    backgroundColor: "{colors.surface-3}"
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.accent-ink}"
    typography: "{typography.row}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 14px"
  button-primary-hover:
    backgroundColor: "{colors.accent-hover}"
  button-quiet:
    backgroundColor: "transparent"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 14px"
  button-quiet-hover:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink}"
  button-sm:
    height: "32px"
    padding: "0 11px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 12px"
  select:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "38px"
    padding: "0 34px 0 12px"
  badge:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink-2}"
    typography: "{typography.badge}"
    rounded: "{rounded.pill}"
    padding: "2px 9px"
  badge-ok:
    backgroundColor: "{colors.accent-soft}"
    textColor: "{colors.accent}"
  badge-info:
    backgroundColor: "{colors.info-soft}"
    textColor: "{colors.info}"
  badge-warn:
    backgroundColor: "{colors.warn-soft}"
    textColor: "{colors.warn}"
  badge-bad:
    backgroundColor: "{colors.bad-soft}"
    textColor: "{colors.bad}"
  badge-muted:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink-3}"
  row:
    backgroundColor: "transparent"
    textColor: "{colors.ink}"
    typography: "{typography.row}"
    rounded: "{rounded.control}"
    padding: "11px 10px"
  row-hover:
    backgroundColor: "{colors.surface-2}"
  row-active:
    backgroundColor: "{colors.surface-3}"
  strip:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "18px 20px 16px"
  attention-item:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.md}"
    padding: "12px 14px"
  attention-item-hover:
    backgroundColor: "{colors.surface-2}"
  feed-block:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.lg}"
    padding: "20px"
  disclosure:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.md}"
    padding: "12px 14px"
  sheet:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "20px 20px 0 0"
    width: "100%"
    padding: "0 20px"
  sheet-desktop:
    rounded: "0"
    width: "460px"
    padding: "0 28px 28px"
  nav-rail-item:
    backgroundColor: "transparent"
    textColor: "{colors.ink-2}"
    rounded: "{rounded.control}"
    padding: "10px 12px"
  nav-rail-item-hover:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.ink}"
  nav-rail-item-active:
    backgroundColor: "{colors.accent-soft}"
    textColor: "{colors.accent}"
  tab-item:
    textColor: "{colors.ink-3}"
    height: "64px"
  tab-item-active:
    textColor: "{colors.accent}"
  category-dot:
    rounded: "{rounded.pill}"
    size: "10px"
  category-bar:
    backgroundColor: "{colors.surface-2}"
    rounded: "{rounded.pill}"
    height: "6px"
  map-form:
    backgroundColor: "{colors.surface-2}"
    rounded: "{rounded.md}"
    padding: "16px"
  error:
    backgroundColor: "{colors.bad-soft}"
    textColor: "{colors.bad}"
    rounded: "{rounded.control}"
    padding: "10px 14px"
---

# Design System: tally

Recorded 2026-08-22 from the built web UI (`packages/tally-server/src/tally_server/ui/`: `static/tally.css`,
`static/tally.js`, the Jinja2 templates, `present.py`). The stylesheet is the normative source for every value
below; where the direction contract in `templates/base.html` and the build differ, the build wins and the prose says so.
Book navigation and management refreshed 2026-09-06 from the same source.
Book selection extended 2026-09-19 from `templates/book_picker.html`, `templates/base.html`, `routes.py` and
`static/tally.css` in that UI directory.
Feed disconnection and reconnect extended 2026-09-19 from the feed templates and `ui/feeds.py`; existing tokens and
components are reused.
Account statement import history extended 2026-09-19 from `routes.py`, the account/import/feed templates and
`static/tally.css`; existing typography, colors, disclosures and status treatments are reused.

## Overview

**Creative North Star: "The Category Standard, Played Straight"**

tally's web UI is a well-made personal-finance app and nothing more exotic than that. The direction chosen over three
dealt worlds (seed `ef88f261`, recorded in `PRODUCT.md › Brand Commitments`) was the convention itself, executed at
Copilot Money's craft bar: mobile-first, generous type, one accent, soft per-category colour used only as data colour,
polished motion, plain language. It refuses both of its neighbours. It is not a KPI-card dashboard (there are no stat
cards in a grid, no chart library, no sparkline) and it is not a terminal ledger (no hledger syntax leads a line). The
household member reads "August 2026 · Net +$6,154.47", sees whether anything is waiting on them, scans merchants and
categories, and taps one to see exactly where it sits in the books.

The structural thesis is one scrolling column: summary, then attention (only when non-empty), then activity. On a
phone that column runs under a top bar with the wordmark and labeled book selector and above a four-tab bottom bar; from 900px it gains a 232px side
rail and the detail sheet becomes a right-hand panel. Detail is always a disclosure, never a page: a transaction row
opens a `<dialog>` whose upper half is plain English and whose lower half, headed "In the books", is the full hledger
truth (postings, paths, feed id, run, commit). That row-to-sheet moment is the product's mechanism made visible and
the one place the system allows a shadow.

Materially the world is green-grey and flat. Surfaces differ from the canvas by a single hairline and a half-step of
tone; depth comes from tonal layering, not elevation. The only saturated colours are the deep green accent (actions,
selection, income, positive net) and, strictly for exceptions, amber and red. Category hues exist as 10px dots and 6px
bars and never as text or fills. Figtree carries everything, with tabular lining figures wherever money appears.

**Key Characteristics:**
- One column, summary → attention → activity; detail as a sheet, never a page.
- Green-grey neutrals, a single deep green accent, amber/red reserved for exceptions.
- Category colour is data colour: dots and bars only, keyword-mapped then hashed.
- Figtree throughout; hierarchy carried by weight (500 / 600 / 650 / 700) and negative tracking, not by many sizes.
- Hairline separators and tonal surfaces; one shadow in the whole system (the sheet).
- Plain English leads; the hledger path is one disclosure away in monospace.
- Amounts are right-aligned tabular figures with an explicit sign and a colour redundant with the sign.

## Colors

A green-grey neutral ramp with one deep green accent, two exception colours, one informational blue, and a sixteen-key
soft category palette used only as data colour. Every token has a light and a dark value; the dark set is applied by
`prefers-color-scheme: dark` alone (there is no manual theme toggle) and `color-scheme: light dark` lets native
controls follow.

### Primary
- **Ledger Green** (`accent`, light `#157a5b` / dark `#4fc79a`): the one action colour. Primary buttons, links, the
  active rail item and tab, the "By category" link-through, form focus borders, `accent-color` and `caret-color`.
  Also the income category dot (`cat-income` aliases it) and, via `pos`, every positive amount. 5.29:1 on white,
  8.19:1 on the dark surface.
- **Ledger Green, pressed** (`accent-hover`, `#0f6449` / `#6fd6ae`): primary-button hover only.
- **Accent Tint** (`accent-soft`, `#dff1e8` / `#173627`): the active rail item's fill, the "ok / linked / done / reconciled"
  badge fill, the running-progress track, and text selection. Accent on this tint is 4.51:1 light, 6.26:1 dark.
- **On Accent** (`accent-ink`, `#ffffff` / `#0a1b13`): text and icon on a filled accent button (5.29:1 / 8.45:1).

### Secondary (attention and status)
- **Caution Amber** (`warn` `#8f5400` / `#f1b75c`, on `warn-soft` `#fff1d6` / `#3a2a10`): the "needs attention" icon
  disc for uncategorized and unlinked items, the "not linked" and "off by $…" reconciliation badges, the
  "Uncategorized" status badge, the missing-secret inline warning, and a sync run that finished with warnings
  (the "done with warnings" block, the "N warnings" badge, `tone-warn` run notes). 5.47:1 / 7.68:1 on its tint.
- **Mismatch Red** (`bad` `#b3261e` / `#ff8d83`, on `bad-soft` `#fbe7e5` / `#3d1a17`): the bank-versus-books mismatch
  attention icon, "failed" badges, error blocks, the mismatch count in feed facts and failed-run errors (`tone-bad`).
  A run that *succeeded* with warnings is amber, never red: the operator must be able to tell "done with warnings" from "broken".
  Never used for an ordinary negative amount. 5.50:1 / 6.91:1 on its tint.
- **Status Blue** (`info` `#2b5fb3` / `#8fb5f3`, on `info-soft` `#e3ebf9` / `#1b2b47`): only the "queued" and "running"
  badges. 5.17:1 / 6.79:1.

### Tertiary (category data colour)
Sixteen keys, each a light and a dark value tuned for a 10px dot on the surface: `cat-green`, `cat-orange`,
`cat-blue`, `cat-teal`, `cat-indigo`, `cat-purple`, `cat-pink`, `cat-sky`, `cat-amber`, `cat-cyan`, `cat-rose`,
`cat-lime`, `cat-slate`, plus `cat-income` (the accent), `cat-transfer` (`#8a96a0` / `#8e9aa4`) and `cat-none`
(`#b5bdb8` / `#5b655f`, drawn as a 2px ring rather than a filled dot). Assignment lives in `present.py`:
`CATEGORY_COLORS` maps common second-level category words (groceries → green, dining → orange, housing / rent /
mortgage → blue, utilities → teal, transportation / fuel → indigo, subscriptions → purple, entertainment → pink,
travel → sky, household / home → amber, electronics → cyan, shopping / gifts → rose, health / medical → lime,
interest / fees / insurance / taxes → slate); anything else hashes (`crc32`) into one of twelve buckets. Income
accounts are always the accent; transfers, opening balances and uncategorized items take the two greys. The colour
key reaches CSS as a `c-<key>` class that sets `--c`, which the dot and the bar read.

### Neutral
- **Canvas** (`canvas`, `#f3f5f3` / `#0f1311`): the page background behind everything.
- **Surface** (`surface`, `#ffffff` / `#171c19`): the summary strip, attention items, feed blocks, facts blocks,
  disclosures, the sheet, the desktop rail, inputs, the translucent tab bar (92% surface, blurred).
- **Surface, raised** (`surface-2`, `#eaeeeb` / `#1f2622`): row and nav hover, default and muted badge fill, the
  default button, the mapping editor's tonal panel, the run-status block, the category bar track.
- **Surface, pressed** (`surface-3`, `#dfe5e1` / `#29312c`): row `:active`, default-button hover, shimmer highlight.
- **Ink** (`ink`, `#15201a` / `#e9ede9`): headings, merchant names, amounts (spend is ink, not red), body text.
  16.75:1 / 14.59:1 on surface.
- **Ink, secondary** (`ink-2`, `#536059` / `#b0b8b3`): row meta (category · account), ledes, quiet-button text, rail
  items at rest, attention detail, neutral-tone amounts. 6.59:1 / 8.51:1.
- **Ink, tertiary** (`ink-3`, `#5f6c66` / `#8a958f`): labels (`dt`, day headers, table headers, strip notes), hledger
  paths, tab-bar items at rest, chevrons, muted text, zero amounts. The floor for small text: 5.49:1 on surface and
  4.69:1 on surface-2 in light, 5.57:1 / 4.99:1 in dark.
- **Hairline** (`line`, `#e1e6e2` / `#252c28`): every separator: row bottoms, block borders, the rail's right edge,
  the tab bar's top edge, section underlines, `kv-tech` rules.
- **Hairline, strong** (`line-strong`, `#c7cfca` / `#38423c`): input and select borders, the quiet button's border,
  the sheet's grab handle, breadcrumb slashes, the thin scrollbar.
- **Focus** (`focus`, `#1f8f6a` / `#5fd4a8`): the 2px `:focus-visible` outline (4.04:1 against white; above the
  3:1 non-text floor, and 9.43:1 in dark).
- **Backdrop** (`backdrop`, `rgba(12,20,16,.45)` / `rgba(0,0,0,.6)`): behind the open sheet, with a 2px blur.

### Named Rules
**The One Green Rule.** The accent is the only colour that means "you can act here" or "money came in". Buttons,
links, the active section, income dots and positive amounts share it; nothing decorative borrows it.

**The Exceptions-Only Warmth Rule.** Amber and red appear only when something needs a person: an uncategorized or
unlinked item, a bank/books mismatch, a failed run, an error. Ordinary spending is ink. A healthy household shows no
warm colour at all.

**The Data Colour Rule.** Category hues are drawn only as the 10px (14px in the sheet header) dot and the 6px bar
fill. They never colour text, backgrounds, borders or icons.

**The Sign-and-Colour Rule.** Every amount carries its sign in the glyphs (a true minus `−`, an explicit `+` for
income and positive net) and its colour only restates it: `tone-pos` accent, `tone-neg` ink, `tone-neutral` ink-2,
`tone-zero` ink-3. Colour alone never carries meaning.

## Typography

**Display Font:** Figtree (variable, 300–900, self-hosted `static/fonts/figtree.woff2` + italic; `font-display: swap`)
with system-ui, -apple-system, Segoe UI, Roboto, sans-serif.
**Body Font:** Figtree (same face).
**Label/Mono Font:** ui-monospace, SFMono-Regular, Menlo, Consolas, monospace, reserved for hledger paths, feed ids,
commit SHAs, file names and CLI commands (`code`, `code.path`).

**Character:** one friendly geometric sans doing every job, so the interface reads as a single calm voice. Hierarchy
comes from weight and tracking rather than from many sizes: the scale runs from 0.72rem to 2.1rem, and tracking
tightens as size grows (−0.01em at section titles, −0.025em at page titles, −0.03em on the big figures).

### Hierarchy
- **Display** (700, 2.1rem, 1.2, −0.03em, tabular): the net figure in the summary strip and net worth on Balances.
  The largest thing on the home screen. Its siblings, In and Out, are 600 at 1.25rem with −0.015em.
  The sheet's amount (2rem, −0.03em) and the account-page balance (1.75rem, −0.03em) are the same role at slightly
  smaller size.
- **Headline** (700, 1.75rem phone → 2rem at 900px, 1.15, −0.025em, `text-wrap: balance`): page titles (Activity,
  Balances, Feeds, Books, an account's name). The login title and the brand use the same weight at 1.75rem / 1.25rem.
- **Title** (650, 1.05rem, −0.01em): section titles ("Needs attention", "Spending", "Assets", "The journal"). The
  strip's period title is the same role at 1.15rem; a connector's name is 700 at 1.25rem with −0.02em; the sheet's
  merchant line is 650 at 1.15rem.
- **Body** (400, 1rem, 1.5): ledes and login copy, limited to 62ch (`.lede`). Most UI text is smaller.
- **Row** (600, 0.95rem): merchant names, category names, attention titles, button labels, row amounts (with
  −0.01em), posting names (0.925rem). Weight 600 is what makes a line the lead line.
- **Meta** (400, 0.82–0.9rem, ink-2): the second line under a row title ("Dining · Visa"), attention detail,
  feed meta. Native-commodity amounts under a USD figure are 500 at 0.75rem in ink-3.
- **Label** (500–600, 0.8rem, ink-3, +0.01 to +0.02em): `dt` labels in the strip and key-value lists, day headers,
  stacked-table labels, the sheet's "Transaction" caption (600, +0.02em), table headers (0.75rem, 600).
  Tab-bar labels are 600 at 0.72rem. Labels are sentence case; nothing in the system is uppercase.
- **Badge** (600, 0.75rem, 1.5): status chips.
- **Path** (mono, 0.8rem, ink-3, `overflow-wrap: anywhere`): hledger account paths and other identifiers.

### Named Rules
**The Tabular Money Rule.** Every element that can hold an amount (`.row-amt`, `.fig dd`, `.cat-amt`, totals,
balances, posting amounts, `td.num`) sets `font-variant-numeric: tabular-nums lining-nums` and never wraps.
Amounts are right-aligned; on a phone the row's amount column is `auto` and the title column ellipsises instead.

**The Weight-Not-Size Rule.** Inside a row the lead and the meta line differ by 0.13rem and two weights; inside the
strip the net and its siblings differ by weight 700 vs 600 as much as by size. Add hierarchy with weight (500 →
600 → 650 → 700) and ink tier before reaching for a new size.

**The Plain-English Lead Rule.** The first line of anything is a display name from `present.py` ("Ally Checking",
"Electric" under "Utilities", "Uncategorized"); the hledger path appears second, in mono, at 0.8rem in ink-3, or
behind a disclosure. Never as the lead label.

## Layout

A single centred column. `.page` is `max-width: 720px` with 20px side padding on a phone and 40px from 900px;
`.page-wide` (Feeds, Sync runs) stretches to 1040px because its table needs the room; the standalone transaction
page and the login form are narrower (560px; `min(100% − 40px, 380px)`).

**Phone (< 900px).** `.app` is a flex column: a top bar holding the wordmark and a labeled native book selector (padding `10px + safe-area-top`
20px 10px), the main column, and a fixed bottom tab bar (`--tabbar-h: 64px` plus the bottom safe-area inset) with
four equal cells: Activity · Balances · Feeds · Books. The tab bar is 92% surface with a 12px saturating blur and a
hairline top. `main` reserves `64px + 28px + safe-area` at the bottom so the last row clears the bar, and
`scroll-padding-bottom` does the same for keyboard focus. Log out lives in the Books page's foot (`.only-phone`),
not in the header.

**Desktop (≥ 900px).** `.app` becomes a two-column grid `232px minmax(0, 1fr)`. The rail is sticky, full-height,
surface-coloured with a hairline right edge, padded `28px 16px 20px`, and stacks wordmark → book selector → nav list (2px gaps,
10px radius items) → a bottom-anchored quiet Log out button. The top bar and tab bar are hidden. `main` gets
`36px 0 64px`. The nav has four items; a future agent surface would take a fifth slot here and in the tab bar,
which is why both are plain lists.

**Before book selection.** The header and picker share a centred width (maximum 1040px), with the usual page
gutters and safe-area padding. Cards sit in up to three equal columns with 20px gaps; two cards use a narrower
group (maximum 640px). Below 600px they stack with 16px gaps, retaining a substantial minimum height (224px;
248px at larger widths). The header can wrap. This shell remains a single column at desktop widths.

**Breakpoints** (only three): 600px (the summary strip goes from a two-column grid with Net spanning the top row
to `1.4fr 1fr 1fr` with Net first and a hairline between it and In/Out), 720px (tables stop stacking; the mapping
form goes two-column), 900px (rail, side-panel sheet, larger page titles, 40px gutters).

**Spacing rhythm.** A 4px base: 4 / 8 / 12 / 16 / 20 / 28 / 32 / 40, with 6, 10, 14 and 18 used as half-steps inside
components (row padding `11px 10px`, strip padding `18px 20px 16px`, attention items `12px 14px`). Sections are
separated by 28px (strip, attention) or 32px (categories); days by 22px; page head to content 20px. Balances runs
three tiers: 40px between Assets and Debts, 28px between the groups inside them, and tight hairline rows within a group.
Rows and category items bleed 10px into the gutter (`margin: 0 -10px; padding: 11px 10px`) so their hover fill is
wider than their text column.

**Page structure by surface.**
- Activity: page head (title + period select) → strip → attention (absent when empty) → day-grouped rows → a
  "Showing the newest N of M" note when capped.
- Categories: back link → head with period select → period title → Spending list → Income list, each with a
  right-aligned total in its header rule.
- Balances: head → net-worth strip (Net worth / Assets / Debts, plus a BTC valuation footnote) → "Assets" and
  "Debts" sections (700 at 1.25rem, −0.02em), each holding groups (Bank, Fintech, …) headed by a label-tier rule
  (name as a link and total, 600 at 0.85rem in ink-2, hairline beneath) over account rows with chevrons. A row's
  meta line names only what sits between the group and the leaf ("Georgiasown" under Bank), never the group itself.
- Account: breadcrumb path → head with a dot, the name, the mono path beneath, and a right-aligned balance block →
  for accounts kept by hand, Import statement / Record a balance actions and Statement history / Statement processing
  disclosures → "Inside X" sub-account rows → "Transactions" toolbar with period select → rows.
- Feeds: head with Connect/All runs → shared-connections lede inside `.page` (same inset as the title) → one
  `.feed-block` per connector: name, status badge + relative time, facts line, Refresh; run status slot; the
  accounts table; a "Recent runs" disclosure. Incomplete disconnections remain visible above connected feeds;
  custom filedrop connectors sit in a collapsed "File sources · advanced" disclosure after connected feeds, with
  completed disconnections in a following collapsed "Disconnected feeds" disclosure. The built-in manual feed has
  no card here; statement upload and history live on the account.
- Books: lede → "Your books" facts block with the book list and rename/create forms → selected-book journal,
  Currencies, History and Engine facts blocks. The forms reuse existing fields, inputs and buttons and wrap on phones.
- Agent connections: Settings breadcrumb → title and access/data-sharing explanation → one-time setup reveal
  after creation → connection list and named create form in the existing facts block. Members see their own
  connections; the operator sees all connections with their creator. Rows show last use and a quiet Revoke action.
- Login: centred card-less column: brand in accent, title, one sentence, token field, full-width primary button.

## Elevation & Depth

Flat by tonal layering. Surfaces sit on the canvas with a 1px `line` border and a half-step of lightness; hover
is the next tone up (`surface-2`), press the one after (`surface-3`). Nothing at rest casts a shadow. The single
exception is the sheet, which is modal and therefore above the page: it carries `--shadow` and a dimmed, 2px-blurred
backdrop. The phone tab bar uses translucency and blur rather than a shadow to separate from scrolling content.

### Shadow Vocabulary
- **Sheet lift** (`box-shadow: 0 18px 48px -16px rgba(15,32,24,.35), 0 2px 6px -2px rgba(15,32,24,.12)`; dark:
  `0 18px 48px -12px rgba(0,0,0,.7), 0 2px 6px -2px rgba(0,0,0,.5)`): the open `<dialog>` only.
- **Focus ring** (`0 0 0 3px color-mix(in srgb, var(--accent) 35%, transparent)` with an accent border): inputs and
  selects on `:focus-visible`. Everything else uses the 2px `focus` outline at 2px offset.

### Named Rules
**The One Shadow Rule.** Only the sheet casts a shadow. Cards, blocks, buttons and the rail are separated by a
hairline and a tone; if a new surface seems to need a shadow it is probably a modal, or it should be a hairline.

**The Tone Ladder Rule.** Interactive rest → hover → active is `transparent/surface → surface-2 → surface-3`, with
a 120ms ease. No borders appear or thicken on hover; no element scales.

## Shapes

Rounded but not bubbly. Radii step with the size of the thing: 6px on the focus outline, 8px on a hovered table
cell or in-block summary, 10px on controls (buttons, inputs, selects, rows, rail items, the error block, inline
warnings), 12px (`--radius`) on attention items, disclosures, the run-status block and the mapping form, 16px
(`--radius-lg`) on the summary strip, feed blocks and facts blocks, 20px on the top corners of the phone sheet
(0 on the desktop panel), and `999px` for badges, dots, bars, the grab handle and attention icon discs.

Borders are 1px hairlines, never thicker, and never doubled: a block with a border contains no bordered block.
Inside a feed block the "Recent runs" disclosure drops its border and radius and becomes a hairline-topped section;
the mapping editor is a tonal `surface-2` panel with no border; the summary strip's inner divider is a single
hairline. Controls that sit on a surface (inputs, selects, the quiet button) use `line-strong` so they read as
controls against the hairline around them.

Icons are one inline SVG sprite (`partials/icons.html`): 24-unit grid, `stroke-width: 1.75`, round caps and joins,
`fill: none`, `currentColor`, drawn at 1.25rem by default (1.4rem in the tab bar, 1.1rem in buttons, 1rem inline
with text, 2rem in empty states). Twenty-two glyphs, no icon font, no emoji.

The favicon (added 2026-09-06) is the one mark drawn in that grammar: a five-bar tally gate, four round-capped white
strokes and the diagonal that closes the count, on a Ledger Green (`accent`) tile with a 22% corner radius. The bars
sit on odd coordinates of a 32-unit grid so they land on whole pixels at 16px; the tab icon uses a 2.2-unit stroke and
the 180px+ home-screen rasters a 2.8-unit one, the way a face has optical sizes. The same deep green tile serves both
themes (white strokes carry the shape on a dark tab strip). Geometry lives once in
`packages/tally-server/scripts/favicons.py` (`make icons`), which writes `favicon.svg`, `favicon.ico`,
`apple-touch-icon.png` and the manifest icons under `static/`. It is a favicon, not a logo decision (open decision 5).
The Android maskable icon insets the complete mark to 80% around its centre so the
stroke caps fit the safe circle; the other icon sizes retain their existing geometry.

Home-screen installation (2026-09-07): Activity offers a dismissible inline invitation,
with the 48px existing icon beside a short benefit and Add tally / Not now actions.
The public `/install` guide, also reachable from login and Settings, uses the same
Figtree, green-grey palette, 80px icon and native disclosures for device instructions.
The browser's install button appears only when its native prompt is available.
Installed mode suppresses promotion; Settings reports that tally is already running
as an app. Phone actions are at least 44px high. Safe-area insets protect the page,
top bar, rail and bottom navigation. Normal system status-bar styling is retained.
The reconnect page uses the same palette and inline tally geometry, with system text
as an intentional no-network fallback and one Try again action. See `docs/PWA.md`.

### Named Rules
**The No-Nesting Rule.** Never place a bordered container inside a bordered container. Subdivide a block with a
hairline rule or a tonal panel instead.

## Components

The whole vocabulary is in `static/tally.css`; class names below are for reference, not for copying into new
markup without the pattern around them.

### Buttons
- **Shape:** 10px radius, 38px tall (`.btn-sm` 32px, 36px on a phone for touch), `0 14px` padding, weight 600 at
  0.925rem, optional leading 1.1rem icon with a 6px gap. Press nudges 1px down over 80ms.
- **Primary** (`.btn-primary`): accent fill, `accent-ink` text; hover `accent-hover`. One per block: Refresh, Link
  account, Log in (full width via `.btn-wide`). Dims to 70% while its htmx request is in flight.
- **Default** (`.btn`): `surface-2` fill, ink text; hover `surface-3`.
- **Quiet** (`.btn-quiet`): transparent, `ink-2` text, `line-strong` border; hover `surface-2` and ink. Used for
  Log out, All runs, Link / Change, Ignore, Unlink, Cancel, and the sheet's close (`.btn-icon`, 36px square).
- **Disabled:** 45% opacity, `not-allowed` cursor, and always a `title` that says why ("Today's refresh budget is
  used up", "A refresh is already running", "Claim the connector first").

### Badges
- **Style:** pill, `2px 9px`, 600 at 0.75rem, `surface-2` / `ink-2` by default.
- **Variants:** `ok / done / mapped` accent-soft + accent ("linked", "reconciled", "done"); `running / queued`
  info; `warn / unmapped` amber ("not linked", "off by $1,234.56", "Uncategorized"); `failed / bad` red;
  `ignored / muted` `surface-2` + ink-3 ("ignored", "disabled", "dry run"). Labels are lowercase words, never codes.

### Transaction row (signature)
The household's line: `dot · title / meta · amount`, a grid `auto minmax(0,1fr) auto` with a 12px gap, `11px 10px`
padding bleeding 10px into the gutter, 10px radius, hairline bottom (transparent on the last row of a day). The
title is 600 at 0.95rem and ellipsises; the meta line (category · parent · account, or the transfer route, or
"Opening balance · account") is ink-2 at 0.82rem; the amount is 600 tabular, never wraps, and stacks a native
commodity (`0.015 BTC`) beneath in 0.75rem ink-3. Hover `surface-2`, active `surface-3`, no underline. The whole
row is an `<a href="/b/{book_id}/txn/{index}">` that htmx redirects into the sheet (`hx-target="#sheet-body"`, no URL push), so
it also works as a plain page. Rows are grouped under day headers ("Today", "Yesterday", "Sat, Aug 15",
"Mon, Aug 3 (upcoming)") styled as 0.8rem 600 ink-3 with a hairline beneath. Account rows (`.row-acct`) drop the
dot and add a trailing chevron.

### Summary strip
A `surface` block, 16px radius, `18px 20px 16px`, holding a period title with an optional "through Aug 24" note, a
`<dl>` of figures (Net at 2.1rem / 700 first and largest; In in accent; Out in ink with a minus), and a
"By category ›" accent link. Under 600px Net spans the top row over a hairline; from 600px the three sit in a
`1.4fr 1fr 1fr` row with a hairline to Net's right and In/Out baseline-aligned to the bottom. The Balances page
reuses it for Net worth / Assets / Debts with a footnote line.

### Attention item
Rendered only when there is something to do. A `surface` link block, 12px radius, `12px 14px`, hairline border:
a 2.2rem icon disc (warm-soft fill + warm ink, or red for mismatches), a 600 title and an ink-2 detail, and a
trailing chevron. Copy is a sentence with the count first: "1 account doesn't match the bank" (the feed's own word: "the wallet" for Bitcoin, see PRODUCT.md Feed vocabulary), "3 transactions
aren't categorized yet".

### Category item
A link holding a `cat-row` grid (dot · name · percentage in ink-3 · amount) over a 6px pill `bar` whose `bar-fill`
width is relative to the largest category in the list (minimum 2%) and scales in from the left over 420ms on first
paint (`@starting-style`). Percentages show "<1" rather than rounding a real amount to nothing.

### Detail sheet (signature)
A `<dialog class="sheet">`. On a phone: bottom-anchored, full width, `max-height: 88dvh`, 20px top corners, a 40px
grab handle, a caption bar ("Transaction" in 0.8rem ink-3 + a quiet close button), a scrolling body padded 20px plus
the bottom safe-area. From 900px: a 460px right-hand panel, full height, square corners, hairline left edge. Its
content is the sheet header (large dot, 2rem amount in the sign's tone, merchant at 1.15rem, long date), a
key-value list (Category → link, Account → link, native Amount, Memo (labelled "Bank memo" for bank feeds), Status badge), and an open "In the
books" disclosure listing each posting as display name + mono path + tabular amount, followed by a `kv-tech` list
(Journal entry #, Feed id, Connector, tags, Written to file + time, Sync run # + commit). While loading, the empty
body shows a 160px shimmer block. Opened by htmx, it restores focus to the row on close; Escape and the backdrop
close it; a plain link inside it closes it before navigating.

### Key-value list
`.kv`: rows of `7.5rem minmax(0,1fr)`, `dt` in 0.85rem 500 ink-3, `dd` at 0.95rem with `overflow-wrap: anywhere`.
`.kv-tech` is the same list behind a hairline top rule at 0.875rem for provenance. Used in the sheet and the
Books page.

### Disclosure
`<details class="disclosure">`: `surface`, 12px radius, hairline border; the summary is a 600 line with a 1rem
chevron that rotates 90° over 160ms when open; when open the summary gains a hairline beneath. Inside a feed block
it loses its border and becomes a hairline-topped section (the No-Nesting Rule).

### Inputs / Fields
- **Style:** `surface` fill, 1px `line-strong` border, 10px radius, 38px tall, `0 12px`, inherits the UI font;
  selects hide the native arrow and draw the sprite chevron at right (`padding-right: 34px`, weight 500).
- **Multiline:** standalone form textareas retain the input treatment with automatic height, a minimum height
  of 6rem, `10px 12px` padding and vertical resizing. Preserve the requested row count so public keys and
  descriptors remain readable; associate their instructions with the field using `aria-describedby`.
- **Hover:** border to `ink-3`. **Focus:** border to accent and a 3px 35%-accent ring, no outline.
- **Field:** label above at 0.8rem 600 ink-2, 4px gap. Checkboxes are native (`accent-color` green) with the label
  text at 0.85rem ink-2.
- **Error:** a red-tinted sentence block beneath the form, `role="alert"`.
- **Period select:** the same select, `min-width: 9.5rem`, inside a form that swaps its view on `change` with a
  160ms opacity dip (`.period-view.htmx-request { opacity: .5 }`) and a view transition.

### Tables
`.table`: 0.9rem, left-aligned, `10px 10px` cells, hairline row bottoms, headers 0.75rem 600 ink-3, numeric columns
right-aligned and tabular, a `cell-title` / `cell-meta` pair per cell. Under 720px the header row disappears and
every row stacks as a block with each cell a `7rem 1fr` grid labelled from `data-label`. Link rows highlight
`surface-2` on hover with 8px end-cap radii (desktop only).

### Mapping editor
A hidden `editor-row` beneath its account row, toggled by the Link / Change button (`aria-expanded`,
`aria-controls`, focus moved to the first field and returned on cancel). The form is a `surface-2` tonal panel,
12px radius, 16px padding, one column on a phone and two from 720px: declared-account select, new-account text
input (placeholder per feed kind, e.g. `assets:bank:ally-checking` for a bank, `assets:bitcoin:cold-storage` for a wallet), history-from date, an assert-balance checkbox, then Link account
(primary) · Ignore · Unlink · Cancel (quiet, small).

### Run status
A `surface-2` block, 12px radius, `12px 14px`, `role="status" aria-live="polite"`. While queued or running it polls
every 2s and shows a 3px accent progress rule sliding along the top edge (40% wide, 1.4s, infinite) over a sentence
("Checking with the bank… started just now · 2 requests so far"; a wallet reads "Checking with your node…"). When done: badge + sentence with counts, window
and commit, per-account lines with reconciled / off-by badges, and any error as a red block.

Bitcoin wallet setup reuses this status container and polite 2-second polling. Active setup says "Loading wallet
history", adds a percentage when available, and explains that the page can be closed while the scan continues.
Completion directs the operator to refresh the feed and choose the accounts' destination book. Interrupted or
failed setup uses an amber sentence with the error and a quiet "Resume setup" action when the saved connection
can be reused; otherwise the latest failed attempt offers "Edit setup details" and "Remove failed setup".
A failed registered feed with no linked accounts also offers "Remove failed feed" beside the failure, with
confirmation that credentials are forgotten while books, import history and the Bitcoin Core wallet remain.
Editing posts to that same setup, and the submit action says "Save and retry setup". Public setup details are
prefilled where saved; RPC credentials are never displayed. The signature count sits directly below the public
keys and becomes required for multiple keys. New forms suggest an unused connection ID. Input and Core wallet
validation return errors on the form before saving; submit shows "Checking the wallet and node connection…"
and disables repeat submission while waiting. Source: `templates/partials/bitcoin_setup.html`. The setup form requires pasted RPC credentials; cookie-file
authentication remains CLI-only. Status reads do not acquire connection locks.

### Account statement imports
The account's primary "Import statement" action opens the existing CSV upload, column-mapping and preview flow in
the normal page column. The preview explains matching transaction identities, overlapping-statement warnings and
source retention before submission. Submit returns to that book's account at Statement history; acceptance alone
does not imply completion. Errors use the existing alert treatment with a link back to the account.

Statement history uses the existing disclosure, with a count in its summary and hairline-separated rows. Each row
leads with a text status badge and filename, followed by submission time, source availability, any result message
and an Import details link for tracked uploads. Pending, Processing, Completed, Completed · warnings, Failed and
Retained source reuse the queued, running, done, warning, failed and muted badge treatments respectively. A source
retained before tracking explicitly says its original result is unknown. Repeated uploads remain separate events;
matching transaction identities are imported once.

The history opens automatically for pending or failed imports or an active shared refresh. Status sentences explain
pending work and failure; pending and failed rows offer quiet "Retry import", disabled on the account while a refresh
is active. The history polls every two seconds during a shared refresh and reloads the account when it ends so
balances and transactions update too. History rows use 14px vertical padding, 6px paragraph margins and an 8px gap
above actions. Status and filename wrap with 6px / 10px gaps; long filenames can break anywhere on phones.

The separate, initially collapsed Statement processing disclosure offers quiet "Refresh statements" and All refresh
results. Its copy explains that processing covers retained files and recorded balances across accounts and books.
Import details repeats the file's status and source availability, offers primary Retry import for pending or failed
events, and labels the associated run "Shared refresh". Counts and warnings may include other files; they are never
presented as this upload's totals. While processing, details directs the reader back to the account for live progress.

Feeds keeps custom filedrop connectors in "File sources · advanced", with the existing mapping, inbox, refresh and
run controls. Nested feed blocks use only a top hairline, no rounded border and no horizontal padding. Its hint
directs statement uploads to accounts on Balances; the built-in manual feed card is absent.

Sources in `packages/tally-server/src/tally_server/ui/`: `routes.py`, `templates/account.html`, `templates/import.html`,
`templates/statement_import.html`, `templates/macros.html`, `templates/partials/account_imports.html`,
`templates/partials/feed_card.html`, `templates/connectors.html` and `static/tally.css`. Evidence in
`.impeccable/review/`: `import-history-{desktop,mobile}.png`, `import-failed-mobile.png`, `import-detail-mobile.png`
and `import-file-sources-mobile.png`.

### Feed disconnection and reconnect
The operator's quiet "Disconnect feed" action opens a confirmation page in the existing narrow page column.
Plain-language consequences precede an affected-accounts table across **all books**, with account name, secondary
monospace path, book and last known check. The table uses the existing labelled stack on phones. Explain that
updates stop, the saved credential and balance checks are removed, and accounts, imported transactions and run
history stay; removing checks does not resolve earlier mismatches. Bitcoin confirmation also preserves the Core
wallet and descriptors. Use the existing primary "Disconnect feed" and quiet "Cancel" buttons.

An incomplete disconnection stays visible as an amber status sentence with primary "Retry disconnecting" for the
operator; other readers are directed to the server operator. Completed history is collapsed by default, retaining
account destinations, historical reconciliation wording, recent runs, All runs and a quiet operator-only Reconnect
action. Reconnect reuses the credential or Bitcoin form, explains the same-source requirement and duplicate risk,
and keeps the original feed ID read-only through validation errors. Errors retain the reconnect heading and action;
credentials must be entered again. These states reuse the established fields, disclosures and alert treatment.

Sources: `templates/connectors.html`, `templates/connector_disconnect.html`, `templates/connector_form.html`,
`templates/bitcoin_form.html` and `ui/feeds.py`. Desktop and phone evidence is in `.impeccable/review/`:
`feed-disconnect-{desktop,mobile}.png`, `feed-history-{desktop,mobile}.png`,
`reconnect-error-{desktop,mobile}.png` and `bitcoin-reconnect-error-{desktop,mobile}.png`.

### Agent setup reveal
The existing reveal treatment presents the install command, then MCP configuration, with a quiet copy button
for each. A disclosure offers the HTTP API credential and tool path. The heading names the created connection;
the explanation says to copy now because the credential is shown only once. The configuration carries the
selected book and dedicated agent credential. The shared operator key is never part of the reveal.

Code uses the existing surface fill, gently curved corners (8px), inset padding (`8px 10px`) and small mono text
(0.85rem). Preformatted reveal code preserves line breaks while wrapping (`white-space: pre-wrap`), and long
strings can break anywhere so the install command and JSON fit the phone column. Copy controls copy the full
value. Source: `templates/agents.html`, `ui/agents.py` and `pre.reveal-code` in `static/tally.css`.

### Navigation
- **Phone tab bar:** four cells, icon 1.4rem over a 0.72rem 600 label, ink-3 at rest, accent when
  `aria-current="page"`, ink-2 on hover.
- **Desktop rail:** wordmark (700, 1.35rem), labeled book selector, then a list of `10px 12px` items with a 1.25rem icon and a 0.95rem 500
  label in ink-2; hover `surface-2` + ink; current `accent-soft` + accent at 600. Log out is a small quiet button
  pinned to the rail's foot.
- **Settings access:** the operator's desktop rail footer shows Settings beside the existing People entry;
  members reach Settings through their name in the footer. On phones, Books exposes Settings for either
  principal. Settings leads to Agent connections through a facts block and quiet "Manage agent connections"
  link; the connection page retains the Settings breadcrumb and active footer state.
- **Book selector:** visible in the desktop rail and phone header, with a persistent "Book" label and native
  select using the existing control style. Its minimum height is 44px; long names ellipsise. The phone control
  sits beside the wordmark, capped at 65% of the header width or 260px. Book-scoped navigation uses
  `/b/{book_id}/...`; switching preserves the top-level section and current period, while details and standalone
  forms return to the destination book’s Activity overview. The selector and book-list links warn before discarding
  unsaved form input.
- **Back links and breadcrumbs:** `.backlink` (chevron + section name, 0.9rem 500 ink-2) above a page title;
  `.crumbs` on an account page lists each ancestor display name separated by a `line-strong` slash.

### Book selection

“Choose a book” presents the first three books in their existing registry order as substantial, squarish link
cards. Additional books follow in a “More books” section: a simple one-column table with a visible “Book” header,
hairline row separators and full-width links. It stays a table on phones. Both treatments open `/b/{book_id}/`.

Cards use the existing Figtree face, surface fill, strong hairline border and rounded corners (16px), with generous
inset space (24px). A book icon precedes the wrapping name (1.35rem, weight 600); “Open book” and a chevron sit at
the bottom in the accent. Hover changes the fill to `surface-2` and border to accent over 120ms; press uses
`surface-3`. Cards and table links retain the global visible keyboard-focus ring and theme tokens. No shadow or
new colour system is introduced.

Before a book is selected, the authenticated multi-book shell shows the tally brand, Profile and Log out; the
two actions have a minimum height of 44px. The book selector, section rail and phone tabs appear once a book is
opened. Unscoped Profile/Settings pages retain this selection shell. A single available book bypasses the picker
through the existing redirect. Sources: `templates/book_picker.html`, `templates/base.html`, `routes.py` and
the book-selection rules in `static/tally.css`.

### Empty states
Centred, `40px 16px`, a 2rem ink-3 icon, a 600 ink title and a 0.9rem sentence limited to 38ch. Titles name the
period or the thing ("No transactions in August 2026.", "No feeds yet."); the sentence teaches the next step
("Connect one: SimpleFIN Bridge covers most US banks, cards and brokerages, and Strike connects directly."), with
the primary action beneath when the viewer can take it (the operator's "Connect a feed" button).

### Error block
A `bad-soft` fill with `bad` text, `10px 14px`, 10px radius, 0.9rem, `role="alert"`. The text is a sentence
("That transaction could not be loaded.", "<period error> Showing this month instead."), never a code.

### Motion
All transitions are short and functional; nothing moves for decoration.
- 80ms: button press nudge. 120ms ease: background / colour / border on hover for rows, buttons, nav, inputs.
- 160ms: disclosure chevron rotate, period-view opacity dip, htmx page view transitions (`globalViewTransitions`).
- Sheet: in 260ms `cubic-bezier(.2,.8,.2,1)` (up 40px on a phone, in from the right 32px on desktop); out 180ms
  ease-in (24px); backdrop fades in over 200ms. The JS waits for `animationend` before calling `close()`.
- 420ms `cubic-bezier(.2,.8,.2,1)`: category bars grow from zero on first paint.
- Ambient only while waiting: 1.2s shimmer in the empty sheet body; 1.4s progress slide while a run is active.
- `prefers-reduced-motion: reduce` collapses every animation and transition to 0.01ms, disables view transitions,
  closes the sheet without animating, and replaces the sliding progress rule with a static half-opacity bar.

## Do's and Don'ts

### Do:
- **Do** lead every line with the plain-English display name from `present.py` and put the hledger path second,
  in mono at 0.8rem ink-3, or behind "In the books".
- **Do** set money in tabular lining figures, right-aligned, never wrapping, with an explicit sign: a true minus
  (`−`) for outflows, `+` for income and positive net, and a tone class that only restates the sign.
- **Do** keep the home screen in its order: period title and select, the strip with Net largest, the attention
  list only when non-empty, then day-grouped rows.
- **Do** open detail in the sheet (bottom sheet under 900px, 460px right panel above) and make the same URL work
  as a page without htmx.
- **Do** separate with 1px `line` hairlines and the `surface → surface-2 → surface-3` tone ladder; reserve the
  shadow for the sheet.
- **Do** use the accent for actions, selection, links and income only; amber and red only for things that need a
  person; category colour only in dots and bars.
- **Do** write labels in sentence case and errors, empty states and disabled-button titles as full sentences that
  say what happened and what to do next.
- **Do** keep every htmx action's request, success and error states present (indicator dim, swapped result,
  `role="alert"` sentence), and poll running work with `aria-live="polite"`.
- **Do** honour `prefers-color-scheme` with the paired `-dark` tokens and `prefers-reduced-motion` with the global
  collapse; keep all text pairs at or above 4.5:1 in both themes (ink-3 on surface-2 is the current floor at 4.69:1).
- **Do** give every interactive element a visible `:focus-visible` ring (2px `focus`, 2px offset) and move focus
  into and back out of any disclosure you open (the sheet and the mapping editor already do).

### Don't:
- **Don't** build a dashboard of KPI cards or a stat grid; the strip is one block with Net first, and balances are
  grouped lists.
- **Don't** add a chart library or canvas charts; the only data graphic is the 6px category bar.
- **Don't** lead with hledger syntax: no `expenses:utilities:electric`, `equity:unclassified`, `ext_id` or a SHA as a
  title, label or badge text.
- **Don't** colour ordinary spending red or any negative amount with `bad`; spend is ink, and red means a mismatch,
  a failure or an error.
- **Don't** nest a bordered container inside a bordered container, or add shadows, thicker borders or hover scaling
  to blocks and rows.
- **Don't** use uppercase labels, kickers, eyebrows, letter-spaced caps, glyph or emoji icons, or a second typeface
  beyond the mono for paths.
- **Don't** add a centred spinner; loading is the period-view dim, the sheet shimmer, or the progress rule.
- **Don't** remove the labeled book selector from the phone header or desktop rail after book selection; keep
  Log out in the rail foot and the Books page foot. Before selection, use the brand/Profile/Log out shell above.
- **Don't** commit hostnames, IPs, tokens, real household data or deployment details into templates, copy or
  sample figures; label synthetic data as such where a viewer could mistake it.
- **Don't** invent any of the still-open product decisions below.

### Open decisions (product, not design; recorded so the build's interim choice is not mistaken for policy)
1. **Display-name source.** The build derives names from the leaf segment of the account path
   (`present.display_name`: title case, an abbreviation map, `equity:unclassified` → "Uncategorized"). A declared-name
   mechanism in `accounts.journal` remains a product decision.
2. **Category colour assignment.** The build uses `CATEGORY_COLORS` keyword mapping with a `crc32` hash into twelve
   buckets for everything else. Declared colours, or a different key (top-level vs second-level), are undecided.
3. **Merchant cleanup.** None: the journal description is shown as written, with the bank memo in the sheet.
   Any future cleanup must stay reversible in the sheet.
4. **The future agent surface.** Both navigation lists have four items and no reserved label; a fifth item ("Ask" or
   otherwise) is a product decision and must fit the tab bar's equal-cell grid.
5. **A wordmark or logo.** None exists; "tally" is set in the UI face at 700. The favicon's tally-gate tile
   (Shapes) is the only drawn mark and is not a logo commitment. Nothing here binds identity beyond the lowercase
   name.

Review corrections (2026-09-19): changed accepted files use an amber **Source changed** badge and
review guidance without Retry; successfully read empty accounts use **No transactions**. Statement
processing shows the remaining daily request budget and disables Refresh when exhausted. A refused
refresh returns to the account with an announced explanation, including cross-process contention.
Untracked files say “No tracked upload; original result unknown,” without guessing when they arrived.

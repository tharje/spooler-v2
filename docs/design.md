# Spooler design guide

How Spooler looks and why, so everyone working on it builds pages that look like one product. It applies to the frontend in `web/`.

When this guide and the code disagree, the theme in `web/src/routes/layout.css` wins, and this guide gets fixed.

## Principles

- **Calm until something needs you.** Most of the time a printer is fine, and the page should look quiet. Colour is for state: a warning, an error, something done. Not for decoration.
- **The printer is the main thing.** The camera, the progress and the controls come first. Settings and details sit one step away.
- **Works on a phone.** Every page has to work at 360 px wide with a thumb, not just on a desktop.
- **Follows the system, light and dark equal.** Spooler starts in the mode the browser or the operating system is set to. Both have to look finished, not one of them as an afterthought.
- **Plain words.** Short labels in English, saying what happens ("Pause", "Link a spool"), not how it works inside.

## Prototypes first

New designs, pages and components start as a throwaway, self-contained HTML prototype: one file that opens in a browser, with made-up data. It goes on the issue or the pull request so we can look at it, discuss it and refine it before anything is built. It is for discussion, not code to merge.

## Logo

The logo is an orange spool seen from the side (two circles and four spokes) on a dark rounded square. It is in `web/static/icon.svg` and is used as-is: no other colours, no stretching, no effects. Next to the name it is shown as the icon followed by "Spooler" in semibold.

## Colours

The brand colour is **Spooler orange, `#ff6b2b`**, as in the logo. In the interface it is used for the main action on a page, the active menu item, progress, the selected option in a group and focus rings. Other buttons are secondary, outline or ghost, so the orange one stands out.

The interface colours are tokens in `layout.css`, written in OKLCH. Light values are the default; dark values sit under `.dark`. The hex values below are approximate, for reference.

| Token | What it is for | Dark | Light |
|---|---|---|---|
| `primary` | Main action, active item, progress | `#f96119` | `#ea5300` |
| `background` | Page | `#0a0a0a` | `#fafafa` |
| `card` | Cards, dialogs, menus | `#141416` | `#ffffff` |
| `foreground` | Text | `#f5f5f5` | `#18181b` |
| `muted-foreground` | Secondary text, labels, icons | `#9797a0` | `#62626c` |
| `muted` | Quiet backgrounds (chips, idle badges) | `#242427` | `#f0f0f1` |
| `border` | Lines and outlines | white 10 % | ink 12 % |
| `destructive` | Destructive buttons (Delete, Stop) | `#f14445` | `#df2225` |

The orange is a step darker in light mode so it stays readable on white.

### State colours

Four roles say what a state means. Use the role, never a fixed colour, so it reads well on both backgrounds.

| Role | Means | Dark | Light |
|---|---|---|---|
| `info` | Working: printing, preparing | `#7bd0f9` | `#0070ab` |
| `success` | Done or fine: complete, connected, on | `#6ce5b5` | `#007d50` |
| `warning` | Needs a look: paused, low filament, service due | `#fec84b` | `#ab5f00` |
| `danger` | Something is wrong: error, empty spool, failed | `#fda19e` | `#cc2827` |

Idle, offline and cancelled are not a colour: they use `muted`.

A badge is the role at 15 % behind the role as text (`bg-warning/15 text-warning`). A notice box adds a border at 40 % (`border-warning/40`).

### Spool colours

Filament colours come from the spool and are shown as they are, in a round swatch with a thin border so black and white spools are visible on either background. A spool without a colour gets the muted colour, never a made-up grey.

## Type

- **Font:** Inter, falling back to the system sans-serif. Monospace only for codes, logs and g-code.
- **Sizes:** the Tailwind scale (`text-sm` for most of the interface, `text-xs` for labels). The two smallest, for dense card details, are `text-2xs` (11 px) and `text-3xs` (10 px), defined in the theme.
- **Weights:** regular for text, medium for labels and buttons, semibold for titles and numbers that matter (temperatures, percentages).
- Small labels above values (NOZZLE, SPOOL) are uppercase `text-xs` in `muted-foreground` with letter spacing.

## Shape and spacing

- **Corners:** `--radius` is 0.75 rem (12 px) for cards and dialogs; buttons and inputs are a step smaller. Swatches and status dots are round.
- **Spacing:** the Tailwind 4 px scale. Cards have 16 px inside, 12–16 px between cards.
- **Depth:** borders, not shadows. A dialog dims and blurs what is behind it.
- **One radius family:** cards are 12 px; blocks and controls inside them are 8 px; pills are only
  for a state or a badge (status, warning, progress). Circles are for round objects (a reel, the
  status dot).
- **An outline or a fill means a control or something to look at.** A pressable surface stays quiet
  (no border, no fill) until hover; state adds the highlight (the active spool slot, a warning).

## Components

- The new frontend uses **shadcn-svelte** (the vega style) on bits-ui, with **lucide** icons. Use the shipped components, and keep `components/ui/` as the CLI generates it.
- A new component of our own is only for when nothing shipped fits. Propose it first (what it is for and why no shipped one fits) and build it once it is agreed.
- Spooler's own components live in `web/src/lib/spooler/`: today the spool reel, the printer picker and the shared confirm dialog, among others.
- Icons are lucide, 16 px (`size-4`) next to text, in the text's colour.
- **Badges and pills use sentence case:** capitalise the first word and proper names or firmware identifiers (`Service due`, `Untested`, `In queue`); keep compact prefixes such as `fw 02.02.00.03` as they are.
- A control keeps its place. A state change may add or hide an action (Pause and Stop appear
  while printing), but the controls already there do not move — on the printer card the power
  button stays at the far left, with pause and stop next to it.
- A destructive action always asks first, with the shared confirm dialog (`ask()`).
- Results show as a toast (svelte-sonner): short, one line where possible.

### Plugin slots (proposal)

Plugin-provided UI follows the slot contract in `docs/frontend-compatibility.md`: the server
describes a slot, Spooler's own components render it, and a plugin never injects HTML or JavaScript
into a core slot. Everything a slot renders follows this guide (light and dark, 360 px, theme
tokens, labels). Custom elements and iframes are the explicit escape hatch from #182.

## CSS rules

- No inline `style` attributes.
- Values that change (a spool colour, a position along the progress bar) are passed only as CSS variables to a class: `style:--swatch={colour}` with `.swatch` reading `var(--swatch)`.
- Colours and sizes come only from the theme. No hex, `rgb()` or palette colours such as `text-amber-300` in components; use the tokens and roles above. If something new is needed, add a token to `layout.css` for both modes.
- Scrollbars are thin and take the border colour, in both modes.

## Light and dark mode

- Spooler follows the browser's or the operating system's setting (`prefers-color-scheme`) by default, and live: when the system switches, Spooler switches too.
- Settings offers System, Light and Dark. The choice is stored in the browser (`localStorage` key `theme`: `light` or `dark`, no value for System) and shared by the current and the new frontend.
- It is applied before the first paint, so the page never flashes the other mode.
- Check every new page in both modes, and on a phone, before asking for review.

### Vendor themes (optional)

Spooler can take on a palette that matches the printer vendor or the slicer, for example when it runs inside OrcaSlicer's Device tab, so it looks seamless there. A vendor theme:

- only changes theme tokens (colours, and corner radius if needed), as another set of values next to light and dark in `layout.css`;
- never changes the logo, the layout or what the state roles mean: a warning still reads as a warning;
- is off by default and chosen by the user, or by the host it runs in.

## Accessibility

- Text has at least 4.5:1 contrast against its background (3:1 for large text and icons). The role colours are chosen for this in both modes.
- State is never shown by colour alone: there is always a word or an icon too ("Paused", "Low").
- Every icon-only button has a label (`aria-label` or `title`).
- Everything can be reached and used with the keyboard, and focus is visible (the orange ring).

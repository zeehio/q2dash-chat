# QMD-first bidirectional Canvas editor with server-side commits

The app moves from a stacked chat-and-preview page to a right chat sidebar, a central Canvas with an Edit/Interact toggle, and a single full-QMD source panel with line numbers below it. The Working Draft (`working_qmd`) remains the only editable state: the Canvas is a rendering of it and visual edits (select, inline markdown, code, drag/resize, clone/delete, tabs, move across tabs, adding components) are applied as q2dash studio operations or validated QMD replacements through one server-side commit pipeline. Every commit checks a per-dashboard Draft Revision, validates with q2dash, updates the Working Draft, records a unified undo step, persists the draft with a debounce and invalidates the render cache; stale commits are rejected without merge. The full behaviour specification is [docs/editor.md](../editor.md).

## Considered Options

- **Two independent editor states synchronized in the browser** (DOM ↔ text): rejected because chart components, frontmatter definitions and grid placement cannot round-trip losslessly through `contenteditable`, and every new component type would need its own parser and serializer.
- **Reusable `q2dash studio` as the central editor**: useful as a local single-user app, but it already has its own Rust backend, file-first project model and single-user assumption; q2dash-chat needs app-store drafts, sessions, viewers and an LLM chat that share one mutation path.
- **Separate project model plus QMD export**: rejected because it duplicates schemas and operations already owned by q2dash.

## Consequences

- Bidirectional editing means *QMD is authoritative*: a QMD edit is a commit and a Canvas edit is an operation that produces new QMD. There is no DOM-as-truth synchronization.
- Adding components (other than markdown) is a **Creation Intent** in chat rather than an immediately inserted placeholder, so models, metrics and inputs are created together with valid QMD in one turn.
- One code panel (complete QMD with line numbers) replaces any component-specific code tab; selecting a component scrolls/highlights its block or frontmatter entry.
- Typing in the QMD editor is coalesced into undo bursts; Canvas operations, suggestion applications and chat turns are separate steps.
- Because parents are positional (`layout[1].children[0]`), selection is tracked by component id or input/parameter name where available and re-resolved after every commit.
- The editor stays desktop-first and forces a desktop-width grid when editing on narrow screens so `col`/`row`/`w`/`h` remain meaningful.

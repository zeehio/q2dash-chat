# Component-focused chat and validated interaction suggestions

Chat is scoped by an explicit, visible **Component Focus**: selecting a component or sidebar input on the Canvas sets a focus chip and supplies the assistant with its ids/path, kind, title, QMD fragment and related model/metric/input/selection definitions; clearing it returns to dashboard-wide requests. Choosing Plot, Table, KPI or Input from the add menu creates a temporary **Creation Intent** instead of a placeholder component, and the first user message creates the required model/metric/input and component together; existing KPIs, metrics, models and titles are edited through focused chat or the QMD panel rather than bespoke forms. A validated **Interaction Suggestion** pass runs after structural commits and on **Make suggestions → Interactions and filters**, proposes at most three ways to connect existing inputs, components and models (params, click/brush selections, `filter_by`/`self`/reset), and presents them as Apply/Dismiss cards that never mutate the draft until applied as one atomic undo step. The same **Make suggestions** menu also offers **Ideas for the dashboard**, a read-only chat turn for open suggestions that omits/rejects mutating tools and never changes the draft.

## Considered Options

- **Dashboard-wide chat only**: simpler, but the user has to repeat component names/ids and the assistant may edit the wrong model or component.
- **Fixed inspector forms for every q2dash entity**: gives direct editing for known fields but duplicates the q2dash schema in the UI, cannot cover arbitrary edits, and would need a form for every new parameter/metric/selection option.
- **Automatic LLM suggestions on every edit or automatic application**: rejected because it is noisy, expensive and mutates a user's draft without consent; suggestions are deterministic in trigger, bounded in scope, validated before display, and stale cards are not applied.

## Consequences

- The assistant's context builder must include target metadata, source fragment and linked definitions, and prompts must steer ambiguous requests to the focused target while flagging shared-model/metric/input edits.
- A Creation Intent has no layout path or id until it is applied; it is shown as a distinct chip and the resulting component replaces the intent in the focus chip.
- Suggestion cards carry the Draft Revision from generation; any unrelated intervening commit makes the card stale and unapplicable, while applying one card rebuilds the remaining cards of that batch against the new draft/revision so they stay usable and preserve the applied change.
- Suggestions do not invent new inputs or models unless the user explicitly asks; those remain Creation Intent or chat-driven flows.
- The composer's **Make suggestions** action has two explicit paths: *Ideas for the dashboard* is a read-only chat turn (mutating tools omitted and rejected, no QMD/undo change) for open suggestions, while *Interactions and filters* keeps the validated deterministic cards. A visible **New conversation** action clears messages, focus and cards without touching the draft or undo stack.
- All focus, intent and suggestion targets go through the same revision-checked commit pipeline and unified undo stack as direct Canvas and QMD edits.

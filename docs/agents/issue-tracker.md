# Issue tracker: Local Markdown

Issues and specs for this repo live as Markdown files in `.scratch/`.

## Conventions

- One feature per directory: `.scratch/<feature-slug>/`.
- The spec is `.scratch/<feature-slug>/spec.md`.
- Write one file per implementation ticket at `.scratch/<feature-slug>/issues/<NN>-<slug>.md`, numbered from `01`.
- Record triage state in a `Status:` line near the top of each issue file. See [Triage labels](triage-labels.md) for the status strings.
- Append comments and conversation history under a `## Comments` heading at the bottom of the file.

## Publish to the issue tracker

Create the spec or ticket at its path above, creating the directory if needed.

## Fetch the relevant ticket

Read the referenced file. If given a ticket number, resolve it within the relevant feature's `issues/` directory.

## Wayfinding operations

- **Map:** `.scratch/<effort>/map.md` holds Notes, Decisions-so-far, and Fog.
- **Child ticket:** `.scratch/<effort>/issues/<NN>-<slug>.md`, numbered from `01`, with the question in the body and a `Type:` line (`research`, `prototype`, `grilling`, or `task`).
- **Blocking:** Add `Blocked by: NN, NN` near the top. A ticket is unblocked when all listed tickets have `Status: resolved`.
- **Frontier:** Select the first open, unblocked, unclaimed ticket by number.
- **Claim:** Save `Status: claimed` before starting work.
- **Resolve:** Append the answer under `## Answer`, set `Status: resolved`, and add a short finding and a link to the map's Decisions-so-far.

# Reading and delivery

Present core judgments first, followed by their chain, evidence, confidence basis and gaps. Keep labels short; qualifications belong in detail/basis. Preserve counterevidence even when simplifying the picture.

Use the supplied interpreter and scripts/research.py paths:

- graph summary GRAPH reads scope, main judgments, current revision and counts.
- node get GRAPH ID (or another collection) returns one canonical record.
- query chain GRAPH --view timeline|causal|reasoning --focus ID pages whole adjacent arguments. Joint premises are never split into individually sufficient edges.
- query evidence GRAPH --for ID reads direct evidence, including historical evidence of retired objects; --transitive traces argument premises but stops at retired objects and skips retired arguments. Other live paths remain available. Only sources for the returned evidence page are included.
- query gaps GRAPH and history GRAPH have their own --offset/--limit. The default is 20 records; next_offset is null at the end.

render GRAPH --format html --view reasoning --output report.html creates a single offline snapshot.
Use markdown or mermaid for shareable projected reports, json for a complete canonical export.
JSON rejects --view/--focus; the other formats accept only timeline, causal or reasoning.
An existing output requires --overwrite. Outputs stay outside the canonical research directory.

Displayed joint inferences retain every necessary premise, including visibly marked retired premises. The junction requires all premises; it does not assert that they hold. A retired inference itself is omitted from the current chain.

HTML keeps the whole graph but starts at the chosen view/focus; it includes saved excerpts, search, filters, zoom, neighborhood expansion and an evidence sidebar. It never fetches originals or opens a browser itself. HTTP(S) citations require an explicit click; local locators are text with a copy action.

Research files and reports do not follow conversation rollback. history records revision reasons, not restorable snapshots. Inspect the current revision after interruption before retrying a change. Ordinary reports are delivered in the conversation; render files when useful or requested.

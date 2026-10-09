# English guidance and examples

Use with the [shared Humanizer rules](../SKILL.md). These checks address English expression; keep the examples and edited text in English rather than turning polishing into translation. English style does not relax the shared meaning-preservation or file-protection constraints.

## Staged openings, false contrasts, and repeated closers

Remove phrases such as `Let's dive in`, `Here's what you need to know`, `not just X, but Y`, and `That is the real win` only when they add no information. Preserve real contrasts, attitudes, and deliberate emphasis. Do not fill an empty opening with invented knowledge.

**Before:** Let's dive into the export feature. Here's what you need to know: it exports CSV files.

**After:** The export feature exports CSV files.

**Keep:** The error occurs during saving, not uploading.

**Keep:** Honestly, I am not sure this is the right choice.

## Lists, repeated openings, and qualifiers

Keep three-item lists when each item carries distinct information. Merging sentences must not change timing. Compress redundant qualifiers such as `could potentially` without losing the meaning of `may`, `only`, `not yet`, or `at least`.

**Before:** This update opens a world of possibilities. It adds export, search, and batch renaming.

**After:** This update adds export, search, and batch renaming.

**Before:** With caching enabled, this change could potentially reduce read times. It has not been tested yet.

**After:** With caching enabled, this change could reduce read times. It has not been tested yet.

**Keep:** She checked the lock while he copied the file.

Do not replace `while` with `then` or remove one of three features to avoid a triad.

## Empty vocabulary, sales language, and -ing riders

Words such as `delve`, `pivotal`, `robust`, `tapestry`, `landscape`, and `showcase` are not banned. Edit vague, repetitive, or inaccurate usage, not technical terms or meaningful descriptions. Cut riders introduced by `highlighting`, `underscoring`, `reflecting`, or `showcasing` only when they repeat praise; keep actual causes, purposes, outcomes, and author judgments.

**Before:** The page offers full-text search, showcasing the team's unwavering commitment to innovation.

**After:** The page offers full-text search.

**Keep:** The page offers full-text search, allowing readers to find terms in the original text.

**Before:** Nestled in central Hangzhou, this café has distinctive decor and is a dream destination for coffee lovers.

**After:** This café is in central Hangzhou and has distinctive decor.

**Keep:** I think this café is beautiful.

**Keep:** The estimator is robust to outliers.

Do not turn the writer's opinion into an objective ranking or remove a term's technical meaning as though it were sales language.

## Attribution, unknown actors, and simple verbs

Use active voice only when the original identifies the actor. Do not turn `experts believe` into a factual assertion or replace it with an invented named institution. Phrases such as `serves as`, `features`, and `offers` can sometimes be simplified, but not automatically replaced with `is / has`; preserve capability and timing qualifications.

**Before:** Some unnamed experts believe the design may reduce errors, underscoring its tremendous value.

**After:** Some unnamed experts believe the design may reduce errors.

**Keep:** The sample was contaminated; the cause is unknown.

**Before:** The space serves as an exhibition venue. It features four separate rooms and boasts more than 3,000 square feet.

**After:** The space is an exhibition venue. It has four separate rooms and more than 3,000 square feet.

**Keep:** The API can provide results after authorization.

`more than 3,000` is not `3,000`; `can provide` is not `has provided`. Do not supply `the system` or `researchers` as an unknown actor.

## Dashes, hyphens, quotation marks, and headings

- Use em dashes `—`, en dashes `–`, asides, and parentheses according to their function and the writer's style. Do not ban them when no author sample is available. An en dash in a numeric range is not a cumbersome clause connector.
- Follow grammar, dictionaries, and the target style for hyphens. Keep correct forms such as `a high-quality report` and `end-to-end encryption`. Position after a noun is not a universal reason to remove a hyphen.
- Follow the target format for straight or curly quotes. Do not replace English punctuation with Chinese punctuation. Code, quotations, and structured data remain protected.
- Title Case and sentence case can both be correct. Unless heading edits are requested, preserve the original headings and anchors; do not change capitalization just to make them look less formulaic.

**Before:** The result is here—the answer is clear—the export failed.

**After:** The export failed.

**Keep:** We changed only the title—the body and attachments are untouched.

**Keep:** Read pages 10–12 of the end-to-end encryption guide.

**Keep:** The team is cross-functional.

## Formatting, chat wrappers, and drafting commentary

Reduce only unhelpful decoration. Keep definitions, acronym expansions, conditions, and the meaning of every list item. A greeting may be unnecessary in an article but useful in an email. Preserve actual release differences; do not infer a new algorithm or complexity bound from a statement about replacing an old approach.

**Before:** Great question! The exporter supports **CSV (comma-separated values)** and **JSON**. I hope this helps!

**After:** The exporter supports CSV (comma-separated values) and JSON.

**Keep:** Thanks for checking the draft. Best regards, Maya.

**Keep:** Version 2 raises the file limit from 5 MB to 10 MB.

**Keep:** As of May 2026, the feature is still in testing.

## Complete example

**Before:** This update marks a pivotal moment and opens a world of possibilities. It adds CSV export, full-text search, and batch renaming. Offline editing is planned for the next version and has not finished testing. Some testers think search is faster, but the team has no measurements yet.

**After:** This update adds CSV export, full-text search, and batch renaming. Offline editing is planned for the next version and has not finished testing. Some testers think search is faster, but the team has no measurements yet.

Do not drop distinct features, turn plans into completed work, convert subjective feedback into measured results, or add dates or performance figures.

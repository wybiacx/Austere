---
name: skill-creator
description: Create a new Austere skill (a reusable on-demand instruction manual). Use when the user wants to author, scaffold, write, or add a new skill, or asks "how do I make a skill".
---

# Creating an Austere skill

A skill is an on-demand instruction manual: its `name` + `description` always sit
in context cheaply, and you load its full body with the `skill` tool only when a
task matches. Use this guide to author a new, well-formed skill.

## 1. Understand the skill model

A skill is a directory containing a `SKILL.md` file:

```
<name>/
  SKILL.md          # required: frontmatter + instruction body
  reference.md      # optional bundled file(s)
  scripts/...       # optional helper scripts
```

`SKILL.md` format:

```markdown
---
name: <kebab-case-name>
description: <what it does + WHEN to use it>
---
<instruction body in Markdown>
```

Rules:
- The **directory name is the authoritative skill name** — it must equal the
  `name` field, be kebab-case, and be unique.
- A skill with no `description` is skipped, so the description is mandatory.

## 2. Decide the scope (where to create it)

- **Project skill** — `<workspace>/.austere/skills/<name>/` — committed with the
  repo, shared with the team, applies in that workspace.
- **Global skill** — `~/.austere/skills/<name>/` — personal, applies everywhere.

If the user hasn't said which, ask. A project-level skill with the same name
overrides a global one, which overrides a built-in one.

## 3. Write a strong `description` (most important step)

The description is the **only** thing the agent sees when deciding whether to
load the skill. Make it earn its place:
- State **what it does** and **when to use it** in one or two sentences.
- Include concrete trigger words/phrases the user is likely to say.
- Be specific — "Review a diff for correctness bugs and simplifications; use when
  the user asks to review code or a PR" beats "code helper".

## 4. Write the body

- Give concrete, ordered steps — the body is the operating manual the agent
  follows after loading.
- Reference bundled files by **relative path** (e.g. "read `reference.md`").
  When loaded, the `skill` tool lists read-only `austere://skills/<name>/...`
  resource URIs for `read_file`. Scripts also show real execution paths and
  the Python interpreter; use the available shell tool with its ordinary
  approval policy. URIs are not executable paths.
- Keep it focused on one capability. Split unrelated tasks into separate skills.
- Don't restate global safety/approval rules — those always apply.

## 5. Create the files

Filesystem write tools only reach inside the workspace, so the right tool
depends on the scope chosen in step 2:

- **Project skill** (inside the workspace): use `write_file` with the absolute
  path, e.g. `<workspace>/.austere/skills/<name>/SKILL.md` (plus any bundled
  files).
- **Global skill** (under `~/.austere/skills`): this is outside the workspace,
  so filesystem write tools cannot reach it — use `bash` instead (`mkdir -p
  ~/.austere/skills/<name>`, then write `SKILL.md`), which will ask for
  approval. This is the same mechanism skill-installer uses.

## 6. Verify

- Run `/skill reload` so the new skill is picked up — the skill set is cached
  per session, and reload refreshes `/skill list`, the `skill` tool, and the
  LLM's automatic "Available Skills" list without restarting.
- Then `/skill list` should show it with its description.
- (Editing an existing skill's body takes effect immediately; only adding a
  skill or changing its frontmatter needs `/skill reload`.)

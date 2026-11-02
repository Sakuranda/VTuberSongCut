---
name: trellis-spec-bootstrap
description: Connect or refresh SongCut Trellis navigation to its existing documentation and contracts. Use when initializing or repairing the index-only spec tree; do not generate a duplicate set of coding rules.
---

# Connect Existing Documentation

Read `AGENTS.md` and `.trellis/workflow.md` first. SongCut keeps its canonical engineering content in `CONTRIBUTING.md`, existing `docs/`, and `packages/contracts/`.

1. Inspect the existing docs and current `.trellis/spec/` indexes. Resolve paths in this worktree; do not assume another branch's documents are present.
2. Keep `.trellis/spec/index.md` plus useful layer indexes, with links, applicability, Pre-Development Checklist, and Quality Check navigation only.
3. Link the authoritative original for each topic. Remove empty generated templates only after confirming they have no project-authored content or necessary callers. Never extract or copy rules into the spec tree.
4. Populate task `implement.jsonl` and `check.jsonl` with direct paths to relevant existing originals. Indexes help discover them; reading the originals supplies the actual contract.
5. Validate every referenced path and record what was connected. Complete the bootstrap task only when navigation and context loading work; do not make finishing dependent on a Git commit.

If evidence reveals stale documentation, update the existing owner within the user's scope using `trellis-update-spec`. Do not invent rules from code patterns alone or treat planned features as implemented.

Bundled upstream reference material in `references/` describes general Trellis capabilities. Its spec-writing examples are not a request to create new rule documents in this project; use them only for relevant tooling mechanics under the local single-source policy.

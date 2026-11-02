---
name: trellis-update-spec
description: Update existing SongCut documentation and contracts after a durable behavior or design change. Keep Trellis spec files as navigation only; use after implementation or debugging reveals knowledge worth retaining.
---

# Update Canonical Documentation

Follow the single-source policy in `.trellis/workflow.md` and root `AGENTS.md`.

1. Identify the durable change: behavior, API/schema contract, validation or error behavior, operational requirement, or verified lesson. A one-off result belongs in task notes or the journal.
2. Use `.trellis/spec/index.md` and the relevant layer index to locate the existing owning document in `docs/`, `CONTRIBUTING.md`, or `packages/contracts/`. Read it and the relevant implementation before editing.
3. Update that original in place, preserving its language and structure. Include only concrete changed contracts, examples, or check expectations that improve understanding. Do not impose a new seven-section template on existing docs.
4. If no existing owner fits a genuinely new feature, add one focused document within the existing `docs/` structure and link it from the relevant existing index. Do not create another normative tree under `.trellis/spec/`.
5. Change Trellis indexes only when a link, applicability, or source location changes. Never copy normative prose, code examples, API schemas, or testing rules into those indexes.
6. Verify links and consistency with changed behavior. If no durable update is needed, say so and proceed; do not create filler documents.

Use task manifests to reference the canonical files directly. Preserve the distinction between observed implementation, planned work, software checks, and real recording/platform acceptance. Follow the user's existing scope and authorization; documentation work does not require a fresh phase approval or a commit.

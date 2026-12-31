import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { compileFunction } from "node:vm";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

async function load(name) {
  const source = await readFile(
    new URL(`../src/${name}.ts`, import.meta.url),
    "utf8",
  );
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.ESNext,
    },
  });
  return import(
    `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`
  );
}
const { validateProject, DEFAULT_EXPORT_SETTINGS, modelKey, scopedModel } =
  await load("editing");
const { unsyncedClips, matchesCharacterFilter, activeDraft, inProgressDraft } =
  await load("recordings");
const {
  inQueue,
  machineBusy,
  reviewRefresh,
  reviewShortcut,
  nextDraft,
  auditionRange,
} = await load("review");
const { api } = await load("api");
const clip = {
  id: "clip",
  start_ms: 0,
  end_ms: 1000,
  lyrics: [],
  subtitle: { font_size: 120, margin_bottom: 500 },
  export_settings: DEFAULT_EXPORT_SETTINGS,
};
const project = {
  id: "project",
  duration_ms: 1000,
  has_video: true,
  clips: [clip],
};
const draft = {
  id: "draft",
  revision: 4,
  clip_id: clip.id,
  project_id: project.id,
  start_ms: 0,
  end_ms: 1000,
  status: "review",
  has_video: true,
  has_cover: true,
  review_decision: "pending",
  machine_busy: false,
};

test("subtitle autosave accepts both endpoints and rejects adjacent invalid values", () => {
  for (const [font_size, margin_bottom, valid] of [
    [16, 0, true],
    [120, 500, true],
    [101, 401, true],
    [15, 0, false],
    [121, 500, false],
    [16, -1, false],
    [120, 501, false],
    [20.5, 20, false],
  ]) {
    assert.equal(
      validateProject({
        ...project,
        clips: [{ ...clip, subtitle: { font_size, margin_bottom } }],
      }) === null,
      valid,
    );
  }
});
test("render flags take precedence; fallback checks media edits, not naming", () => {
  const pending = (patch) =>
    unsyncedClips(project, [{ ...draft, ...patch }]).length;
  assert.equal(pending({ clip_title: "old" }), 0);
  assert.equal(pending({ needs_render: false, start_ms: 1 }), 0);
  assert.equal(pending({ needs_render: true }), 1);
  assert.equal(pending({ render_reason: "subtitle_changed" }), 1);
  assert.equal(pending({ lyrics: [{ text: "changed" }] }), 1);
  assert.equal(pending({ subtitle: { ...clip.subtitle, font_size: 19 } }), 1);
  assert.equal(pending({ subtitle: clip.subtitle, lyrics: [] }), 0);
  assert.equal(pending({ needs_render: true, machine_busy: true }), 0);
  assert.equal(pending({ needs_render: true, status: "submitted" }), 0);
});
test("a saved title stays in the human queue until there is real machine work", () => {
  const saved = { ...draft, title: "edited", in_progress: true };
  assert.ok(inQueue(saved, "pending"));
  assert.ok(!inQueue(saved, "busy"));
  const rendering = { ...saved, machine_busy: true };
  assert.ok(inQueue(rendering, "busy"));
  assert.ok(!inQueue(rendering, "pending"));
  for (const status of ["submitted", "queued_upstream"]) {
    assert.ok(!inQueue({ ...saved, status }, "pending"));
    assert.ok(inQueue({ ...saved, status }, "submitted"));
  }
});
test("background recognition stays reviewable and trimmed clips can be synced", () => {
  const recognizing = {
    ...draft,
    song: { status: "recognizing" },
    needs_render: true,
  };
  for (const item of [
    recognizing,
    { ...recognizing, machine_busy: undefined },
    { ...recognizing, status: "identifying", machine_busy: undefined },
  ]) {
    assert.equal(machineBusy(item), false);
    assert.equal(activeDraft(item), false);
    assert.equal(inProgressDraft(item), false);
    assert.ok(inQueue(item, "pending"));
    assert.ok(!inQueue(item, "busy"));
    assert.deepEqual(unsyncedClips(project, [item]), [clip]);
  }
  assert.ok(inQueue({ ...recognizing, review_decision: "needs_trim" }, "trim"));
  assert.ok(
    inQueue(
      { ...recognizing, review_decision: "approved", needs_render: false },
      "ready",
    ),
  );
  for (const status of ["preparing", "covering", "submitting"]) {
    const item = { ...recognizing, status, machine_busy: undefined };
    assert.ok(machineBusy(item));
    assert.ok(activeDraft(item));
    assert.ok(inProgressDraft(item));
    assert.ok(!inQueue(item, "pending"));
    assert.ok(inQueue(item, "busy"));
    assert.deepEqual(unsyncedClips(project, [item]), []);
  }
});
test("song results refresh a clean review but preserve dirty fields for a manual merge", () => {
  const current = {
    ...draft,
    project_revision: 7,
    song: { status: "recognizing" },
  };
  const matched = {
    ...current,
    revision: current.revision + 1,
    project_revision: 8,
    song: { status: "matched", title: "识别结果" },
  };
  assert.equal(reviewRefresh(current, matched, false), "replace");
  assert.equal(reviewRefresh(current, matched, true), "merge");
  assert.equal(reviewRefresh(matched, current, false), "keep");
  assert.equal(reviewRefresh(matched, matched, true), "keep");
  const sibling = { ...current, project_revision: 8 };
  assert.equal(reviewRefresh(current, sibling, false), "project");
  assert.equal(reviewRefresh(current, sibling, true), "keep");
  assert.equal(
    reviewRefresh(sibling, { ...current, needs_render: true }, false),
    "keep",
  );
});

test("the rendered SongEditor accepts all manual fields while disabling duplicate recognition", async () => {
  const source = await readFile(
    new URL("../src/SongEditor.tsx", import.meta.url),
    "utf8",
  );
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  });
  const recordings = await load("recordings");
  const require = createRequire(import.meta.url);
  const component = {};
  compileFunction(outputText, ["exports", "require"])(component, (name) =>
    name === "./recordings" ? recordings : require(name),
  );
  const render = (status, edits = null, disabled = false) =>
    renderToStaticMarkup(
      createElement(component.SongEditor, {
        draft: { ...draft, song: { status, message: "提供商信息" } },
        available: true,
        disabled,
        edits,
        onChange() {},
        onIdentify() {},
      }),
    );
  const html = render("recognizing");
  assert.doesNotMatch(html, /<(fieldset|input)[^>]*disabled/);
  assert.equal(html.match(/<input /g).length, 3);
  assert.match(html, /<button[^>]*disabled[^>]*>.*识曲中…/);
  assert.match(html, /正在后台识曲，可随时手动填写歌名或调整切点，手填内容优先。/);
  assert.doesNotMatch(html, /提供商信息/);
  const edits = { title: "我填的歌", artist: "歌手", lyric: "歌词" };
  for (const value of Object.values(edits))
    assert.ok(render("recognizing", edits).includes(`value="${value}"`));
  assert.match(render("recognizing", null, true), /<fieldset[^>]*disabled/);
  assert.match(render("matched"), /提供商信息/);
  assert.doesNotMatch(render("matched"), /<button[^>]*disabled/);
});
test("decisions are reversible; cover review and stale renders prevent ready status", () => {
  const approved = { ...draft, review_decision: "approved" };
  assert.ok(inQueue(approved, "ready"));
  for (const patch of [
    { has_cover: false },
    { needs_render: true },
    { cover_review_required: true },
    { has_video: false },
  ]) {
    assert.ok(!inQueue({ ...approved, ...patch }, "ready"));
    assert.ok(inQueue({ ...approved, ...patch }, "assets"));
  }
  for (const patch of [
    { status: "uncertain" },
    { status: "failed" },
    { song: { status: "unknown" } },
    { song: { error_code: "rate_limited" } },
    { message: "Antigravity 未生成新图" },
  ])
    assert.ok(inQueue({ ...draft, ...patch }, "exceptions"));
  assert.ok(inQueue({ ...draft, review_decision: "skipped" }, "skipped"));
  assert.ok(inQueue({ ...draft, review_decision: "needs_trim" }, "trim"));
  const rows = [draft, { id: "second" }, { id: "third" }];
  assert.equal(nextDraft(rows, draft.id, 1).id, "second");
  assert.equal(nextDraft(rows, "third", 1).id, draft.id);
  assert.equal(nextDraft(rows, draft.id, -1).id, "third");
  assert.equal(nextDraft([], draft.id, 1), undefined);
});
test("review hotkeys ignore IME, form typing and repeats; no key publishes", () => {
  for (const [key, action] of Object.entries({
    " ": "play",
    J: "next",
    k: "prev",
    1: "start",
    2: "middle",
    3: "end",
    Enter: "approved",
    X: "skipped",
    R: "needs_trim",
    E: "edit",
  })) {
    assert.equal(reviewShortcut({ key }, false), action);
    assert.equal(reviewShortcut({ key }, true), undefined);
    for (const patch of [
      { isComposing: true },
      { keyCode: 229 },
      { altKey: true },
      { repeat: true },
    ])
      assert.equal(reviewShortcut({ key, ...patch }, false), undefined);
  }
  assert.equal(reviewShortcut({ key: "s", ctrlKey: true }, true), "save");
  assert.equal(reviewShortcut({ key: "S", metaKey: true }, true), "save");
  assert.equal(
    reviewShortcut({ key: "Enter", ctrlKey: true }, false),
    undefined,
  );
  assert.deepEqual(auditionRange(100, "start"), { start: 0, end: 8 });
  assert.deepEqual(auditionRange(100, "middle"), { start: 46, end: 54 });
  assert.deepEqual(auditionRange(100, "end"), { start: 92, end: 100 });
  assert.deepEqual(auditionRange(5, "end"), { start: 0, end: 5 });
});
test("model preferences cannot leak across characters, including the deployment default", () => {
  const prefs = new Map([[modelKey("ii7"), "voice"]]);
  const catalog = {
    default_model_id: "voice",
    models: [{ id: "voice", available: true }],
  };
  for (const id of ["ii7", "94000", "ssb", "__unassigned__"])
    assert.equal(
      scopedModel(prefs.get(modelKey(id)), id, null, catalog),
      id === "ii7" ? "voice" : null,
    );
  assert.equal(scopedModel("", "ii7", "voice", catalog), null);
  assert.ok(
    !matchesCharacterFilter("ssb", "ii7_01.mp4", "ii7", [
      { id: "ii7", prefix: "ii7" },
    ]),
  );
});
function capture(context) {
  const calls = [];
  context.mock.method(globalThis, "fetch", async (path, init) => {
    if (path === "/api/session") return Response.json({ token: "token" });
    calls.push([path, init.method, init.body ? JSON.parse(init.body) : null]);
    return Response.json({});
  });
  return calls;
}
test("retry scope is explicit even for an empty selection or unassigned filter", async (context) => {
  const calls = capture(context);
  await api.retrySongs(["one", "two"]);
  await api.retrySongs("__unassigned__");
  await api.retrySongs([]);
  assert.deepEqual(
    calls,
    [
      { draft_ids: ["one", "two"] },
      { character_id: "__unassigned__" },
      { draft_ids: [] },
    ].map((body) => ["/api/publishing/retry-songs", "POST", body]),
  );
});
test("reference training uses revision and recording ID, never multipart; default and auto toggles patch separately", async (context) => {
  const calls = capture(context);
  await api.createTrainingDataset("test", "voice", "94000");
  await api.referenceRecording({ id: "set", revision: 7 }, "nas", true);
  await api.updateCharacter("94000", { detector_model_id: "trained" });
  await api.updateCharacter("94000", { auto_detect: true });
  assert.deepEqual(calls, [
    [
      "/api/training/datasets",
      "POST",
      { name: "test", target_name: "voice", character_id: "94000" },
    ],
    [
      "/api/training/datasets/set/samples/from-recording",
      "POST",
      {
        revision: 7,
        recording_id: "nas",
        split: "train",
        import_project_clips: true,
      },
    ],
    ["/api/characters/94000", "PUT", { detector_model_id: "trained" }],
    ["/api/characters/94000", "PUT", { auto_detect: true }],
  ]);
});
test("review decisions and archive send only reversible metadata; uncertainty is not a new submission", async (context) => {
  const calls = capture(context);
  await api.decide(draft, "skipped");
  await api.decide({ ...draft, revision: 5 }, "pending");
  await api.batchDecide(["draft"], "approved");
  await api.batchFrames(["draft"]);
  await api.resolveSubmission(draft, "reopen_review");
  await api.archiveRecording("rec");
  await api.archiveRecording("rec", false);
  assert.deepEqual(calls, [
    [
      "/api/publishing/drafts/draft/decision",
      "PATCH",
      { revision: 4, decision: "skipped" },
    ],
    [
      "/api/publishing/drafts/draft/decision",
      "PATCH",
      { revision: 5, decision: "pending" },
    ],
    [
      "/api/publishing/drafts/batch-decision",
      "POST",
      { draft_ids: ["draft"], decision: "approved" },
    ],
    [
      "/api/publishing/drafts/batch-use-frame-cover",
      "POST",
      { draft_ids: ["draft"] },
    ],
    [
      "/api/publishing/drafts/draft/resolve-uncertain",
      "POST",
      { revision: 4, action: "reopen_review" },
    ],
    ["/api/recordings/rec/archive", "POST", { archived: true }],
    ["/api/recordings/rec/archive", "POST", { archived: false }],
  ]);
});
test("expired sessions invalidate token without replaying a write or changing input", async (context) => {
  const calls = [];
  context.mock.method(globalThis, "fetch", async (path) => {
    calls.push(path);
    return path === "/api/session"
      ? Response.json({ token: "fresh" })
      : Response.json({ detail: "expired" }, { status: 403 });
  });
  const input = Object.freeze({ ...draft, title: "尚未保存" });
  await assert.rejects(api.saveDraft(input.id, input), /expired/);
  await assert.rejects(api.saveDraft(input.id, input), /expired/);
  assert.deepEqual(calls.slice(-3), [
    "/api/publishing/draft",
    "/api/session",
    "/api/publishing/draft",
  ]);
  assert.equal(input.title, "尚未保存");
});

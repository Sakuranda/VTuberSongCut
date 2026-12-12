import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

async function sourceModule(path) {
  const source = await readFile(new URL(path, import.meta.url), "utf8");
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
const { api, projectEdits } = await sourceModule("../src/api.ts");
const { modelForUpload, normalizeProject } =
  await sourceModule("../src/editing.ts");
const legacy = { id: "recording", revision: 7, clips: [], duration_ms: 30000 };

test("new recordings inherit the active model unless the user selected or cleared one", () => {
  const previous = { ...legacy, detector_model_id: "active" };
  const catalog = {
    models: [
      { id: "active", available: true },
      { id: "chosen", available: true },
      { id: "moved", available: false },
    ],
  };
  assert.equal(modelForUpload(null, previous, catalog), "active");
  assert.equal(modelForUpload("chosen", previous, catalog), "chosen");
  assert.equal(modelForUpload("", previous, catalog), null);
  assert.equal(modelForUpload("moved", previous, catalog), null);
  assert.equal(modelForUpload("removed", previous, catalog), null);
  assert.equal(modelForUpload(null, previous, null), null);
  assert.equal(modelForUpload(null, legacy, catalog), null);
  assert.equal(modelForUpload(null, null, catalog), null);
  assert.equal(
    modelForUpload(null, { ...previous, detector_model_id: "moved" }, catalog),
    null,
  );
});

test("old projects require an explicit model and default to automatic device", () => {
  const project = normalizeProject(legacy);
  assert.equal(project.detector_model_id, null);
  assert.equal(project.detector_device, "auto");
  assert.equal(projectEdits(project).detector_model_id, null);
});

test("model and device changes dirty the saved project while preview updates do not", () => {
  const project = normalizeProject(legacy);
  const snapshot = JSON.stringify(projectEdits(project));
  assert.notEqual(
    JSON.stringify(
      projectEdits({ ...project, detector_model_id: "trained-model" }),
    ),
    snapshot,
  );
  assert.notEqual(
    JSON.stringify(projectEdits({ ...project, detector_device: "mps" })),
    snapshot,
  );
  assert.equal(
    JSON.stringify(
      projectEdits({ ...project, preview_file: "preview.mp4", revision: 8 }),
    ),
    snapshot,
  );
  const edited = {
    ...project,
    clips: [{ id: "draft-clip", title: "未保存标题" }],
    detector_model_id: "trained-model",
    detector_device: "mps",
  };
  assert.equal(projectEdits(edited).clips[0].title, "未保存标题");
});

test("save sends the selected model and device with the same revision and clip draft", async () => {
  const originalFetch = globalThis.fetch;
  const project = normalizeProject({
    ...legacy,
    clips: [{ id: "draft-clip", title: "草稿" }],
    detector_model_id: "trained-model",
    detector_device: "cpu",
  });
  const requests = [];
  globalThis.fetch = async (url, init) => {
    requests.push({ url, init });
    return new Response(
      JSON.stringify(
        url === "/api/session" ? { token: "local-session" } : project,
      ),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };
  try {
    const restored = await api.save(project);
    const request = requests.find(
      (item) => item.url === "/api/projects/recording",
    );
    assert.equal(request.init.method, "PUT");
    assert.equal(
      new Headers(request.init.headers).get("X-Studio-Token"),
      "local-session",
    );
    assert.deepEqual(JSON.parse(request.init.body), {
      revision: 7,
      clips: project.clips,
      detector_model_id: "trained-model",
      detector_device: "cpu",
    });
    assert.deepEqual(
      projectEdits(normalizeProject(restored)),
      projectEdits(project),
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test("export preview resolves local names, timestamps, collisions and invalid characters", async () => {
  const { outputNames } = await sourceModule("../src/editing.ts");
  const clip = {
    title: "好/歌",
    performer: "小南",
    original_artist: "",
    start_ms: 3723999,
  };
  assert.deepEqual(
    outputNames(
      "场次.一.mp4",
      [clip, clip],
      "{source} {start} {performer} - {title}",
    ),
    ["场次.一 01-02-03 小南 - 好_歌", "场次.一 01-02-03 小南 - 好_歌 (2)"],
  );
  assert.deepEqual(outputNames("a.mp4", [clip], "{index} {artist}"), [
    "01 未填写原唱",
  ]);
  assert.deepEqual(outputNames("a.mp4", [clip], ".."), ["clip"]);
  assert.deepEqual(outputNames("a.mp4", [clip], "歌".repeat(80)), [
    "歌".repeat(66),
  ]);
});

test("selected render uses the saved project revision, selected clip IDs and output settings", async () => {
  const old = globalThis.fetch;
  const calls = [];
  const { api } = await sourceModule("../src/api.ts");
  globalThis.fetch = async (url, init) => {
    calls.push([url, init]);
    return Response.json({ token: "s" });
  };
  try {
    const settings = { video_format: "mkv", filename_template: "{title}" };
    await api.exportSelection(
      legacy,
      [{ id: "b" }, { id: "c" }],
      "merge",
      settings,
    );
    const [url, init] = calls.at(-1);
    assert.equal(url, "/api/projects/recording/export");
    assert.deepEqual(JSON.parse(init.body), {
      revision: 7,
      clip_ids: ["b", "c"],
      mode: "merge",
      settings,
    });
  } finally {
    globalThis.fetch = old;
  }
});

test("clip IDs work on LAN without crypto.randomUUID", async () => {
  const { newClipId } = await sourceModule("../src/editing.ts");
  const ids = new Set(Array.from({ length: 64 }, newClipId));
  assert.equal(ids.size, 64);
  for (const id of ids) assert.match(id, /^[\da-f]{32}$/);
});
test("trim shortcuts clamp each edge without crossing or leaving the recording", async () => {
  const { trimShortcut } = await sourceModule("../src/editing.ts");
  const run = (key, shift = false) =>
    trimShortcut(key, shift, { start_ms: 2000, end_ms: 4500 }, 6000);
  assert.deepEqual(run("a"), { edge: "start_ms", at: 1000 });
  assert.deepEqual(run("s"), { edge: "start_ms", at: 3000 });
  assert.deepEqual(run("d"), { edge: "end_ms", at: 3500 });
  assert.deepEqual(run("f"), { edge: "end_ms", at: 5500 });
  assert.equal(run("a", true).at, 0);
  assert.equal(run("s", true).at, 4499);
  assert.equal(run("d", true).at, 2001);
  assert.equal(run("f", true).at, 6000);
  assert.equal(run("i"), null);
});

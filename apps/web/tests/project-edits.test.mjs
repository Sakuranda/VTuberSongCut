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
const { locksEditor, mergeBackgroundChanges, modelForUpload, normalizeProject } =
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
  const configured = { ...catalog, default_model_id: "chosen" };
  assert.equal(modelForUpload(null, null, configured), "chosen");
  assert.equal(modelForUpload(null, previous, configured), "chosen");
  assert.equal(modelForUpload("active", previous, configured), "active");
  assert.equal(modelForUpload("", previous, configured), null);
  assert.equal(modelForUpload(null, previous, { ...catalog, default_model_id: "moved" }), "active");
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

test("preview and export keep the cutter editable while detection locks clip edits", () => {
  assert.equal(locksEditor(undefined), false);
  for (const kind of ["preview", "export"])
    assert.equal(locksEditor({ kind }), false);
  for (const kind of ["detect", "prepare"])
    assert.equal(locksEditor({ kind }), true);
});

test("a preview and recognition finishing mid-trim preserve both sets of changes", () => {
  const base = normalizeProject({
    ...legacy,
    preview_file: null,
    clips: [
      { id: "a", title: "旧标题", start_ms: 0, end_ms: 12000 },
      { id: "b", title: "", start_ms: 14000, end_ms: 22000 },
    ],
  });
  const [a, b] = base.clips;
  const local = {
    ...base,
    clips: [
      { ...a, start_ms: 1000 },
      { ...b, title: "手填" },
      { id: "new", title: "新片段" },
    ],
  };
  const preview = { ...base, revision: 8, preview_file: "preview.mp4" };
  const previewed = mergeBackgroundChanges(base, local, preview);
  assert.deepEqual(previewed, { ...preview, clips: local.clips });
  const match = {
    ...a,
    title: "识别的歌名",
    original_artist: "原唱",
    performer: "歌手",
    candidates: [{ title: "候选" }],
  };
  const fresh = { ...preview, revision: 9, clips: [match, b] };
  const expected = {
    ...fresh,
    clips: [{ ...match, start_ms: 1000 }, local.clips[1], local.clips[2]],
  };
  assert.deepEqual(mergeBackgroundChanges(preview, previewed, fresh), expected);
  assert.deepEqual(mergeBackgroundChanges(base, local, fresh), expected);
  assert.equal(a.title, "旧标题");
  assert.equal(local.clips[0].title, "旧标题");
});

test("keeping a hand-entered song is explicit and never overwrites a remote trim or subtitle", () => {
  const base = normalizeProject({
    ...legacy,
    preview_file: null,
    clips: [
      { id: "a", title: "旧标题", start_ms: 0, end_ms: 12000 },
      { id: "b", title: "", start_ms: 14000, end_ms: 22000 },
    ],
  });
  const [a, b] = base.clips;
  const local = {
    ...base,
    clips: [{ ...a, title: "我的修改", start_ms: 1000 }, b],
  };
  const remote = {
    ...base,
    revision: 8,
    preview_file: "preview.mp4",
    clips: [
      { ...a, title: "另一份修改", original_artist: "识别歌手" },
      {
        ...b,
        title: "第二首",
        performer: "主播",
        original_artist: "",
        candidates: [],
      },
    ],
  };
  assert.equal(mergeBackgroundChanges(base, local, remote), null);
  assert.deepEqual(
    mergeBackgroundChanges(base, local, remote, "keep-local-song"),
    { ...remote, clips: [local.clips[0], remote.clips[1]] },
  );
  for (const patch of [
    { id: "other" },
    { revision: 7 },
    { detector_device: "cpu" },
    { clips: [a] },
    { clips: [b, a] },
    { clips: [a, { ...b, start_ms: 15000 }] },
    { clips: [a, { ...b, lyrics: [{ text: "字幕" }] }] },
    { clips: [{ ...a, title: "另一份修改", end_ms: 11000 }, b] },
  ]) {
    const changed = { ...base, revision: 8, ...patch };
    assert.equal(mergeBackgroundChanges(base, local, changed), null);
    assert.equal(
      mergeBackgroundChanges(base, local, changed, "keep-local-song"),
      null,
    );
  }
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

test("browser downloads preserve the vertical separator without renaming the source", async () => {
  const { downloadLink } = await sourceModule("../src/api.ts");
  const href = "/api/publishing/d/video?v=3";
  const name = "歌名 | 歌词（26.12.03）.mp4";
  assert.deepEqual(downloadLink(href, name, "AppleWebKit/605 Safari/605"), {
    href, download: name,
  });
  assert.deepEqual(downloadLink(href, name, "Chrome/134.0"), {
    href: href + "&portable=true", download: "歌名 ｜ 歌词（26.12.03）.mp4",
  });
  assert.equal(downloadLink("/file", name, "Windows NT").href, "/file?portable=true");
  assert.equal(downloadLink(href, "歌名（26.12.03）.mp4", "Chrome/134.0").href, href);
});

test("song title preset and export preview keep Chinese date brackets and the pipe separator", async () => {
  const { songTemplate } = await sourceModule("../src/recordings.ts");
  const { outputNames } = await sourceModule("../src/editing.ts");
  assert.equal(songTemplate, "【{performer}】{title}{lyric}（{short_date}）");
  const clip = {
    title: "晚风",
    performer: "ii7",
    original_artist: "橘",
    start_ms: 0,
  };
  assert.deepEqual(
    outputNames("a.mp4", [clip, clip], "【{performer}】{title} | 花叶（26.12.03）"),
    ["【ii7】晚风 | 花叶（26.12.03）", "【ii7】晚风 | 花叶（26.12.03） (2)"],
  );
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

const { reviewIssue, splitTags, localSchedule, deviceLink } =
  await sourceModule("../src/recordings.ts");
const projectForReview = {
  id: "r",
  revision: 9,
  clips: [{ id: "c", start_ms: 4000, end_ms: 30000 }],
};
const publishData = { ready: true, accounts: [{ id: "account-1" }] };
const readyDraft = {
  id: "d1",
  revision: 3,
  status: "review",
  project_id: "r",
  project_revision: 9,
  clip_id: "c",
  start_ms: 4000,
  end_ms: 30000,
  has_video: true,
  has_cover: true,
  title: "歌曲片段",
  account: "account-1",
  tid: 31,
  tags: ["切片"],
  copyright: 2,
  source: "https://live.bilibili.com/1",
  scheduled_at: null,
};
test("submission requires the exact edited clip, account and ready assets", () => {
  const check = (patch = {}, data = publishData, p = projectForReview) =>
    reviewIssue({ ...readyDraft, ...patch }, data, p);
  assert.equal(check(), "");
  for (const status of [
    "covering",
    "preparing",
    "submitting",
    "submitted",
    "uncertain",
    "failed",
  ])
    assert.ok(check({ status }));
  for (const patch of [
    { clip_id: "missing" },
    { project_id: "other" },
    { project_revision: 8 },
    { start_ms: 4001 },
    { end_ms: 29999 },
    { has_video: false },
    { has_cover: false },
    { account: "missing" },
    { title: "  " },
    { title: "歌".repeat(81) },
    { source: "" },
    { tags: [] },
    { tid: 0 },
  ])
    assert.ok(check(patch), JSON.stringify(patch));
  assert.ok(check({}, { ...publishData, ready: false }));
  assert.ok(check({}, publishData, null));
  assert.equal(check({ copyright: 1, source: "" }), "");
});
test("review handles local scheduling and labels without duplicates", () => {
  assert.equal(localSchedule(null), "");
  const time = Math.ceil(Date.now() / 60000) * 60 + 10800;
  assert.equal(new Date(localSchedule(time)).getTime() / 1000, time);
  assert.equal(
    reviewIssue(
      { ...readyDraft, scheduled_at: time },
      publishData,
      projectForReview,
    ),
    "",
  );
  for (const scheduled_at of [time - 9000, time + 86400 * 15]) {
    assert.ok(
      reviewIssue(
        { ...readyDraft, scheduled_at },
        publishData,
        projectForReview,
      ),
    );
  }
  assert.deepEqual(splitTags("演唱, 翻唱、演唱\n B站，直播 "), [
    "演唱",
    "翻唱",
    "B站",
    "直播",
  ]);
});
test("device login links must be public OpenAI HTTPS addresses", () => {
  const url = "https://auth.openai.com/codex/device";
  assert.equal(deviceLink(url), url);
  const alt = "https://chatgpt.com/codex/device";
  assert.equal(deviceLink(alt), alt);
  for (const bad of [
    "",
    "http://auth.openai.com",
    "https://auth.openai.com:9999",
    "https://auth.openai.com.example.org",
    "https://elsewhere@example.org",
    "https://auth.openai.com@elsewhere.example.org",
    "https://127.0.0.1",
    "javascript:alert(1)",
  ])
    assert.equal(deviceLink(bad), "");
});
test("draft preparation, cover and submit use separate endpoints with saved revisions", async () => {
  const fetchBefore = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url !== "/api/session")
      calls.push([
        url,
        init.method,
        init.headers.has("X-Studio-Token"),
        JSON.parse(init.body),
      ]);
    return Response.json({ token: "mock" });
  };
  try {
    await api.prepareDraft(projectForReview, "c");
    await api.generateCover(readyDraft, "frame");
    await api.generateCover(readyDraft, "cover");
    assert.deepEqual(calls, [
      ["/api/projects/r/clips/c/prepare", "POST", true, { revision: 9 }],
      ["/api/publishing/d1/frame", "POST", true, { revision: 3 }],
      ["/api/publishing/d1/cover", "POST", true, { revision: 3 }],
    ]);
    await api.submitDraft(readyDraft);
    assert.deepEqual(calls.at(-1), [
      "/api/publishing/d1/submit",
      "POST",
      true,
      { revision: 3, confirmed: true },
    ]);
    assert.equal(
      api.draftAsset(readyDraft, "video"),
      "/api/publishing/d1/video?v=3",
    );
  } finally {
    globalThis.fetch = fetchBefore;
  }
});

test("song status and search work for old, ambiguous, and identified drafts", async () => {
  const { matchesDraft, songState } = await sourceModule("../src/recordings.ts");
  assert.equal(songState(readyDraft), "pending");
  assert.equal(matchesDraft(readyDraft, "", "pending"), true);
  const d = {
    ...readyDraft,
    song: {
      status: "uncertain",
      candidates: [{ title: "风吹半夏", artist: "Studio 7" }],
    },
  };
  assert.equal(matchesDraft(d, "studio 7", "uncertain"), true);
  assert.equal(matchesDraft(d, "风吹", "matched"), false);
  assert.equal(matchesDraft(d, "半夏"), true);
  assert.equal(matchesDraft(d, "missing"), false);
  const renamed = {
    ...readyDraft,
    song: { status: "manual", title: "晚风", artist: "橘", lyric: "花叶" },
  };
  for (const word of ["风", "橘", "叶"])
    assert.equal(matchesDraft(renamed, word, "manual"), true);
});

test("recognition alone never blocks a ready draft or hides actual submission issues", () => {
  const check = (patch) =>
    reviewIssue(
      { ...readyDraft, song: { status: "recognizing" }, ...patch },
      publishData,
      projectForReview,
    );
  assert.equal(check({}), "");
  assert.match(check({ title: "" }), /标题/);
  assert.match(check({ has_cover: false }), /封面/);
  assert.match(check({ needs_render: true }), /重新准备成片/);
  assert.match(check({ account: "" }), /账号/);
});

test("recognition and manual correction send only song fields and the current revision", async () => {
  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    assert.ok(init.headers.has("X-Studio-Token"));
    calls.push([url, init.method, JSON.parse(init.body)]);
    return Response.json({ ...readyDraft, revision: 4 });
  };
  try {
    const draft = await api.identifySong(readyDraft);
    await api.saveSong(draft, {
      title: " 晚风 ",
      artist: " 橘 ",
      lyric: " ",
      candidates: [],
      revision: 1,
    });
    assert.deepEqual(calls, [
      ["/api/publishing/d1/identify", "POST", { revision: 3 }],
      [
        "/api/publishing/d1/song",
        "PUT",
        { revision: 4, title: "晚风", artist: "橘", lyric: "" },
      ],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

test("retryableSong flags transient API and busy failures and skips permanent or resolved items", async () => {
  const { retryableSong } = await sourceModule("../src/recordings.ts");
  assert.equal(
    retryableSong({
      ...readyDraft,
      song: { status: "error", message: "识曲服务限流，请稍后重试" },
    }),
    true,
  );
  assert.equal(
    retryableSong({
      ...readyDraft,
      song: {
        status: "uncertain",
        title: "",
        message: "本地听写有相似歌词，请核对候选。连接识曲服务失败，请检查网络后重试",
      },
    }),
    true,
  );
  assert.equal(
    retryableSong({
      ...readyDraft,
      song: { status: "error", message: "片段过短，无法可靠识曲" },
    }),
    false,
  );
  assert.equal(
    retryableSong({
      ...readyDraft,
      song: { status: "uncertain", title: "", message: "不同位置匹配到多首歌曲，请检查是否需要拆分" },
    }),
    false,
  );
  assert.equal(
    retryableSong({
      ...readyDraft,
      song: { status: "matched", title: "已识别" },
    }),
    false,
  );

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([url, init.method, init.headers.has("X-Studio-Token")]);
    return Response.json({ queued: 3, items: [] });
  };
  try {
    const res = await api.retryFailedSongs();
    assert.equal(res.queued, 3);
    assert.deepEqual(calls, [["/api/publishing/identify-retry", "POST", true]]);
  } finally {
    globalThis.fetch = old;
  }
});

test("antigravity OAuth links and explicit cover engine selection validate strictly", async () => {
  const googleAuth =
    "https://accounts.google.com/o/oauth2/auth?client_id=123&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback";
  assert.equal(deviceLink(googleAuth, "antigravity"), googleAuth);
  assert.equal(
    deviceLink("https://antigravity.google/oauth-callback", "antigravity"),
    "https://antigravity.google/oauth-callback",
  );
  // Cross-provider or untrusted links are rejected.
  assert.equal(deviceLink(googleAuth, "codex"), "");
  assert.equal(
    deviceLink("https://auth.openai.com/codex/device", "antigravity"),
    "",
  );
  for (const bad of [
    "http://accounts.google.com/o/oauth2/auth",
    "https://accounts.google.com:8443/o/oauth2/auth",
    "https://accounts.google.com.evil.example/o/oauth2/auth",
    "https://user:pass@accounts.google.com/o/oauth2/auth",
  ]) {
    assert.equal(deviceLink(bad, "antigravity"), "");
  }

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([
      url,
      init.method,
      init.headers.has("X-Studio-Token"),
      init.body ? JSON.parse(init.body) : null,
    ]);
    return Response.json({ token: "mock" });
  };
  try {
    await api.antigravityLogin("start");
    await api.antigravitySubmit("oauth-code-xyz");
    await api.antigravityLogin("cancel");
    await api.generateCover(readyDraft, "cover", "antigravity");
    await api.generateCover(readyDraft, "cover", "codex");
    assert.deepEqual(calls, [
      ["/api/connections/antigravity/start", "POST", true, null],
      [
        "/api/connections/antigravity/submit",
        "POST",
        true,
        { code: "oauth-code-xyz" },
      ],
      ["/api/connections/antigravity/cancel", "POST", true, null],
      [
        "/api/publishing/d1/cover",
        "POST",
        true,
        { revision: 3, provider: "antigravity" },
      ],
      [
        "/api/publishing/d1/cover",
        "POST",
        true,
        { revision: 3, provider: "codex" },
      ],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

test("unsyncedClips detects trimmed or new editor clips and syncProject posts project revision", async () => {
  const { unsyncedClips } = await sourceModule("../src/recordings.ts");
  const proj = {
    id: "p1",
    revision: 12,
    has_video: true,
    clips: [
      { id: "c1", start_ms: 1000, end_ms: 5000, title: "做你的猫" },
      { id: "c2", start_ms: 8000, end_ms: 12000, title: "布灵布灵" },
      { id: "c3", start_ms: 15000, end_ms: 19000, title: "新加片段" },
    ],
  };
  const drafts = [
    {
      id: "d1",
      project_id: "p1",
      clip_id: "c1",
      clip_title: "做你的猫",
      start_ms: 1000,
      end_ms: 5000,
      has_video: true,
      status: "review",
      project_revision: 12,
    },
    {
      id: "d2",
      project_id: "p1",
      clip_id: "c2",
      clip_title: "布灵布灵",
      start_ms: 8200,
      end_ms: 12000,
      has_video: true,
      status: "review",
      project_revision: 9,
    },
  ];
  assert.deepEqual(
    unsyncedClips(proj, drafts).map((c) => c.id),
    ["c2", "c3"],
  );
  assert.deepEqual(unsyncedClips({ ...proj, has_video: false }, drafts), []);

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([url, init.method, JSON.parse(init.body)]);
    return Response.json({ queued: 2, items: [] });
  };
  try {
    const res = await api.syncProject(proj);
    assert.equal(res.queued, 2);
    assert.deepEqual(calls, [
      ["/api/projects/p1/sync", "POST", { revision: 12 }],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

test("cover_review_required blocks submission until approved and cover feedback / subtitle APIs send expected payloads", async () => {
  const { reviewIssue } = await sourceModule("../src/recordings.ts");
  const unapproved = { ...readyDraft, cover_review_required: true };
  assert.match(
    reviewIssue(unapproved, publishData, projectForReview),
    /确认.*封面/,
  );
  assert.equal(
    reviewIssue(
      { ...readyDraft, cover_review_required: false },
      publishData,
      projectForReview,
    ),
    "",
  );

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([
      url,
      init.method || "GET",
      init?.body ? JSON.parse(init.body) : null,
    ]);
    return Response.json({ ok: true });
  };
  try {
    await api.saveAiProxy("http://192.168.31.133:7890");
    await api.generateCover(
      readyDraft,
      "cover",
      "antigravity",
      " 字体调大一点 ",
    );
    await api.approveCover(readyDraft);
    await api.fetchClipLrc("r", "c", "做你的猫", "");
    assert.deepEqual(calls, [
      [
        "/api/connections/proxy",
        "PUT",
        { proxy: "http://192.168.31.133:7890" },
      ],
      [
        "/api/publishing/d1/cover",
        "POST",
        { revision: 3, provider: "antigravity", feedback: "字体调大一点" },
      ],
      ["/api/publishing/d1/cover-approve", "POST", { revision: 3 }],
      [
        "/api/projects/r/clips/c/lyrics/fetch",
        "POST",
        { title: "做你的猫", artist: "" },
      ],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

test("global subtitle style resolution, summary, and subtitle_stale review gating work end-to-end", async () => {
  const {
    DEFAULT_SUBTITLE_STYLE,
    resolveSubtitleStyle,
    subtitleStyleSummary,
    reviewIssue,
    inProgressDraft,
    draftBadge,
  } = await sourceModule("../src/recordings.ts");

  // Untouched auto-slice goes to 待复核, while synced/AI-covered draft stays in 处理中 until submitted
  assert.equal(inProgressDraft({ ...readyDraft, in_progress: false }), false);
  assert.equal(
    inProgressDraft({
      ...readyDraft,
      in_progress: true,
      cover_review_required: true,
    }),
    true,
  );
  assert.equal(
    inProgressDraft({
      ...readyDraft,
      status: "submitted",
      in_progress: true,
    }),
    false,
  );
  assert.deepEqual(
    draftBadge({
      ...readyDraft,
      in_progress: true,
      cover_review_required: true,
    }),
    { state: "pending-confirm", label: "封面待确认" },
  );
  assert.deepEqual(
    draftBadge({
      ...readyDraft,
      in_progress: true,
      cover_review_required: false,
    }),
    { state: "review", label: "待确认投稿" },
  );

  const globalCustom = {
    ...DEFAULT_SUBTITLE_STYLE,
    layout: "double",
    position: "top_left",
    font_size: 64,
    margin_bottom: 84,
    bold: true,
  };
  // Clips without customized=true inherit global style automatically
  const inherited = resolveSubtitleStyle(
    {
      enabled: true,
      layout: "single",
      font_size: 42,
      color: "#FFFFFF",
      highlight: "#FFCF70",
      margin_bottom: 48,
    },
    globalCustom,
  );
  assert.equal(inherited.position, "top_left");
  assert.equal(inherited.font_size, 64);
  assert.equal(inherited.layout, "double");
  assert.match(subtitleStyleSummary(inherited), /双行预告.*左上角.*字号 64.*粗体/);

  // Clips with customized=true use per-clip override
  const overridden = resolveSubtitleStyle(
    {
      enabled: true,
      customized: true,
      layout: "single",
      position: "bottom_right",
      font_size: 46,
      color: "#FFFFFF",
      highlight: "#FFCF70",
      margin_bottom: 50,
    },
    globalCustom,
  );
  assert.equal(overridden.position, "bottom_right");
  assert.equal(overridden.font_size, 46);

  // subtitle_stale blocks submission until re-rendered
  assert.match(
    reviewIssue(
      { ...readyDraft, subtitle_stale: true },
      publishData,
      projectForReview,
    ),
    /全局字幕样式已更新/,
  );

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([
      url,
      init?.method || "GET",
      init?.body ? JSON.parse(init.body) : null,
    ]);
    return Response.json(globalCustom);
  };
  try {
    await api.subtitleDefaults();
    await api.saveSubtitleDefaults(globalCustom);
    await api.saveCoverPreset("主人物：浅金色长直发");
    assert.deepEqual(calls, [
      ["/api/subtitle-defaults", "GET", null],
      ["/api/subtitle-defaults", "PUT", globalCustom],
      [
        "/api/publishing/cover-preset",
        "PUT",
        { cover_pre_prompt: "主人物：浅金色长直发" },
      ],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

test("multi-character matching, badges, filters, and character-scoped API routes work end-to-end", async () => {
  const {
    characterDisplayLabel,
    matchCharacterForSource,
    matchesCharacterFilter,
  } = await sourceModule("../src/recordings.ts");

  const chars = [
    { id: "ii7", name: "ii7", performer: "ii7", prefix: "ii7" },
    { id: "94000", name: "玖肆仟", performer: "玖肆仟", prefix: "94000" },
    { id: "ssb", name: "刷刷堡QwQ", performer: "刷刷堡QwQ", prefix: "ssb" },
  ];

  assert.equal(characterDisplayLabel(chars[0]), "ii7");
  assert.equal(characterDisplayLabel(chars[1]), "玖肆仟 · 94000");
  assert.equal(characterDisplayLabel(chars[2]), "刷刷堡QwQ · ssb");

  assert.equal(
    matchCharacterForSource("ii72026-12-24T20_28_07.flv", chars)?.id,
    "ii7",
  );
  assert.equal(
    matchCharacterForSource("940002026-12-26T20_00_00.flv", chars)?.id,
    "94000",
  );
  assert.equal(
    matchCharacterForSource("ssb2026-12-25T22_24_58.flv", chars)?.id,
    "ssb",
  );
  assert.equal(
    matchCharacterForSource("other2026-12-25.flv", chars),
    undefined,
  );

  assert.equal(
    matchesCharacterFilter("", "ssb2026-12-25T22_24_58.flv", "ssb", chars),
    true,
  );
  assert.equal(
    matchesCharacterFilter("", "ii72026-12-24T20_28_07.flv", "ssb", chars),
    false,
  );
  assert.equal(
    matchesCharacterFilter(
      "",
      "other2026-12-25.flv",
      "__unassigned__",
      chars,
    ),
    true,
  );

  const old = globalThis.fetch;
  const calls = [];
  globalThis.fetch = async (url, init) => {
    if (url === "/api/session") return Response.json({ token: "mock" });
    calls.push([
      url,
      init?.method || "GET",
      init?.body ? JSON.parse(init.body) : null,
    ]);
    return Response.json({ ok: true });
  };
  try {
    await api.saveCoverPreset("刷刷堡立绘设定", "ssb");
    await api.retryFailedSongs("ssb");
    await api.updateCharacter("94000", {
      detector_model_id: "m-94000",
      auto_detect: true,
    });
    assert.equal(
      api.presetImage("abcdef012345", 99, "ssb"),
      "/api/publishing/preset-images/abcdef012345?v=99&character_id=ssb",
    );
    assert.deepEqual(calls, [
      [
        "/api/publishing/cover-preset?character_id=ssb",
        "PUT",
        { cover_pre_prompt: "刷刷堡立绘设定" },
      ],
      ["/api/publishing/identify-retry?character_id=ssb", "POST", null],
      [
        "/api/characters/94000",
        "PUT",
        { detector_model_id: "m-94000", auto_detect: true },
      ],
    ]);
  } finally {
    globalThis.fetch = old;
  }
});

import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import ts from "typescript";

const source = await readFile(
  new URL("../src/training.ts", import.meta.url),
  "utf8",
);
const { outputText } = ts.transpileModule(source, {
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.ESNext,
  },
});
const { annotationIssue, replaceRegion, trainingReadiness } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString("base64")}`
);
const song = { start_ms: 2000, end_ms: 4000, label: "target" };
const chat = { start_ms: 0, end_ms: 2000, label: "speech" };
const sample = {
  name: "第一场.mp4",
  duration_ms: 10000,
  split: "train",
  sha256: "a",
  regions: [song],
  reviewed: true,
};

test("one recording needs explicit singing and non-singing in segment mode", () => {
  const ready = (regions) =>
    trainingReadiness(
      { samples: [{ ...sample, reviewed: false, regions }] },
      "segments",
    );
  assert.match(ready([song])[0], /说话/);
  assert.match(ready([chat])[0], /主播唱歌/);
  assert.match(ready([song, { ...chat, end_ms: 1999 }])[0], /第 2 段短于 2 秒/);
  for (const label of ["speech", "background", "other"])
    assert.deepEqual(ready([{ ...chat, label }, song]), []);
});

test("whole recordings require independent reviewed groups, counting blanks as negatives", () => {
  const validation = { ...sample, sha256: "b", split: "validation" };
  const ready = (...others) =>
    trainingReadiness({ samples: [sample, ...others] }, "full");
  assert.match(ready()[0], /验证集/);
  assert.deepEqual(ready(validation), []);
  assert.match(ready({ ...validation, sha256: "a" })[0], /重复/);
  assert.match(ready({ ...validation, reviewed: false })[0], /复核/);
  assert.match(ready({ ...validation, regions: [chat] })[0], /验证集/);
  assert.match(
    ready({
      ...validation,
      regions: [{ ...song, start_ms: 0, end_ms: 10000 }],
    })[0],
    /验证集/,
  );
});

test("editing replaces only the selected region and validates overlap and duration", () => {
  const updated = replaceRegion(sample, null, chat);
  assert.deepEqual(updated.regions, [chat, song]);
  assert.equal(updated.reviewed, false);
  assert.deepEqual(sample.regions, [song]);
  const longer = { ...song, end_ms: 4500, label: "other" };
  assert.equal(annotationIssue(updated, longer, 1, "segments"), "");
  assert.match(annotationIssue(updated, longer, null, "segments"), /第 2 段/);
  assert.match(
    annotationIssue(updated, { ...song, start_ms: 1999 }, 1, "segments"),
    /第 1 段/,
  );
  const short = { ...song, end_ms: 2050 };
  assert.match(annotationIssue(updated, short, 1, "segments"), /至少 2 秒/);
  assert.equal(annotationIssue(updated, short, 1, "full"), "");
  assert.deepEqual(replaceRegion(updated, 1, longer).regions, [chat, longer]);
  assert.deepEqual(replaceRegion(updated, 0).regions, [song]);
});

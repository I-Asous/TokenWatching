import assert from "node:assert/strict";
import { test } from "node:test";
import { buildSync } from "esbuild";

const { outputFiles } = buildSync({
  entryPoints: [new URL("../src/context.ts", import.meta.url).pathname],
  bundle: true, platform: "node", format: "esm", write: false,
});
const { uploadContextFiles, addAttachments, contextName } = await import(
  `data:text/javascript;base64,${Buffer.from(outputFiles[0].text).toString("base64")}`
);

const MB = 1024 * 1024;
const file = (name, size = 10, type = "text/plain") => ({ name, size, type });

// stands in for useApi(): records each call and answers /contexts/upload-urls with the given rows
function fakeApi(rows) {
  const calls = [];
  const api = async (path, init) => { calls.push({ path, body: JSON.parse(init.body) }); return rows; };
  return { api, calls };
}

// stands in for fetch: records each PUT and answers with the given status
function fakeFetch(status = 200) {
  const puts = [];
  globalThis.fetch = async (url, init) => {
    puts.push({ url, init });
    return { ok: status < 400, status, statusText: status < 400 ? "OK" : "Bad" };
  };
  return puts;
}

test("no files: nothing is requested", async () => {
  const { api, calls } = fakeApi([]);
  const puts = fakeFetch();
  assert.deepEqual(await uploadContextFiles(api, []), { context: [] });
  assert.equal(calls.length, 0);
  assert.equal(puts.length, 0);
});

test("uploads each file to its signed url and returns the context rows", async () => {
  const { api, calls } = fakeApi([
    { filename: "notes.txt", path: "user/a.txt", signed_url: "https://s.test/a", error: null },
    { filename: "spec.pdf", path: "user/b.pdf", signed_url: "https://s.test/b", error: null },
  ]);
  const puts = fakeFetch();
  const files = [file("notes.txt", 12), file("spec.pdf", 34, "application/pdf")];
  const outcome = await uploadContextFiles(api, files);
  assert.equal(calls[0].path, "/contexts/upload-urls");
  assert.deepEqual(calls[0].body.files, [
    { filename: "notes.txt", mime: "text/plain", size: 12 },
    { filename: "spec.pdf", mime: "application/pdf", size: 34 },
  ]);
  assert.deepEqual(puts.map((put) => [put.url, put.init.method, put.init.headers["Content-Type"]]), [
    ["https://s.test/a", "PUT", "text/plain"], ["https://s.test/b", "PUT", "application/pdf"],
  ]);
  assert.deepEqual(outcome, { context: [
    { type: "file", file_link: "user/a.txt", metadata: { name: "notes.txt", size: 12, mime: "text/plain" } },
    { type: "file", file_link: "user/b.pdf", metadata: { name: "spec.pdf", size: 34, mime: "application/pdf" } },
  ] });
});

test("a file with no type is sent as octet-stream", async () => {
  const { api, calls } = fakeApi([{ filename: "data", path: "user/c", signed_url: "https://s.test/c", error: null }]);
  const puts = fakeFetch();
  await uploadContextFiles(api, [file("data", 5, "")]);
  assert.equal(calls[0].body.files[0].mime, "application/octet-stream");
  assert.equal(puts[0].init.headers["Content-Type"], "application/octet-stream");
});

test("any refused file uploads nothing and reports it by index", async () => {
  const { api } = fakeApi([
    { filename: "ok.txt", path: "user/a.txt", signed_url: "https://s.test/a", error: null },
    { filename: "big.bin", path: null, signed_url: null, error: "too big" },
  ]);
  const puts = fakeFetch();
  const outcome = await uploadContextFiles(api, [file("ok.txt"), file("big.bin")]);
  assert.deepEqual(outcome, { rejected: [{ index: 1, error: "too big" }] });
  assert.equal(puts.length, 0);
});

test("a failed upload throws", async () => {
  const { api } = fakeApi([{ filename: "a.txt", path: "user/a.txt", signed_url: "https://s.test/a", error: null }]);
  fakeFetch(403);
  await assert.rejects(uploadContextFiles(api, [file("a.txt")]), /Status 403/);
});

test("a signed url for a different file name throws instead of uploading to it", async () => {
  const { api } = fakeApi([{ filename: "other.txt", path: "user/a.txt", signed_url: "https://s.test/a", error: null }]);
  const puts = fakeFetch();
  await assert.rejects(uploadContextFiles(api, [file("a.txt")]));
  assert.equal(puts.length, 0);
});

test("addAttachments leaves out files over 10 MB and past 10 files, saying why", () => {
  const nine = Array.from({ length: 9 }, (_, i) => file(`f${i}.txt`));
  const { files, notices } = addAttachments(nine, [file("huge.zip", 10 * MB + 1), file("ok.txt"), file("extra.txt")]);
  assert.equal(files.length, 10);
  assert.equal(files.at(-1).name, "ok.txt");
  assert.equal(notices.length, 2);
  assert.match(notices[0], /10 MB: huge\.zip/);
  assert.match(notices[1], /Up to 10 files.*1 left out/);
});

test("addAttachments keeps a file of exactly 10 MB with no notice", () => {
  assert.deepEqual(addAttachments([], [file("edge.bin", 10 * MB)]).notices, []);
});

test("contextName uses the picked name, falling back to the stored file's name", () => {
  assert.equal(contextName({ type: "file", file_link: "user/a.pdf", metadata: { name: "Spec.pdf" } }), "Spec.pdf");
  assert.equal(contextName({ type: "file", file_link: "user/a.pdf" }), "a.pdf");
  assert.equal(contextName({ type: "file", file_link: "user/a.pdf", metadata: { name: "  " } }), "a.pdf");
});

/**
 * Browser smoke test: ingest a document → ask about it → see a cited answer.
 *
 * Drives the real React app in Chromium through the same controls a user
 * clicks (composer ingest menu → file chooser → composer → Enter). The
 * backend is the in-browser fake from `fakeBackend.ts`, so this checks UI
 * wiring and the request contract, not retrieval quality. The answer comes
 * from the streaming endpoint (#167) as SSE events.
 */
import { expect, test } from "@playwright/test";

import { installFakeBackend } from "./fakeBackend";

const DOC_NAME = "kubernetes-notes.md";
const QUESTION = "What is a pod?";
const ANSWER = "A pod is the smallest deployable unit in Kubernetes.";

test("ingest → ask → cited answer", async ({ page }) => {
  const log = await installFakeBackend(page, {
    answer: ANSWER,
    sources: [{ file_path: `notes/${DOC_NAME}`, score: 0.92, namespace: "raw" }],
  });

  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Personal Copilot" })).toBeVisible();

  // 1. Ingest: open the composer's ingest menu and pick a file.
  await page.getByRole("button", { name: "Ingest into this chat" }).click();
  const chooserPromise = page.waitForEvent("filechooser");
  await page.getByRole("button", { name: "Upload files" }).click();
  const chooser = await chooserPromise;
  await chooser.setFiles({
    name: DOC_NAME,
    mimeType: "text/markdown",
    buffer: Buffer.from("# Kubernetes\n\nA pod is the smallest deployable unit.\n"),
  });

  // The upload reached the backend as multipart. Wait for the artifact
  // rail to count the file: that only happens once `/ingest/status` polling
  // reports "done" and the chat records the artifact (asking earlier would
  // race the poll — the file name alone shows up as soon as upload starts).
  await expect.poll(() => log.uploadedFiles).toEqual([DOC_NAME]);
  await expect(page.getByText("1 added · 0 skipped")).toBeVisible();
  await expect(page.getByText(/0 messages · 1 upload\b/)).toBeVisible();

  // 2. Ask: type into the composer and press Enter.
  const composer = page.getByPlaceholder(/Ask a question/);
  await composer.fill(QUESTION);
  await composer.press("Enter");

  // 3. Cited answer: answer text plus a citation card with its match score.
  await expect(page.getByText(ANSWER)).toBeVisible();
  await expect(page.getByText("92% match")).toBeVisible();

  // Streamed, not the JSON fallback; Send is back once the stream is done.
  expect(log.queryPaths).toEqual(["/query/stream"]);
  await expect(page.getByRole("button", { name: "Send" })).toBeVisible();
  // The final answer is persisted exactly once, as the full text.
  await expect
    .poll(() => log.persisted.filter((m) => m.role === "assistant"))
    .toEqual([expect.objectContaining({ role: "assistant", content: ANSWER })]);

  // The question was scoped to the file ingested into this chat.
  expect(log.queries).toHaveLength(1);
  expect(log.queries[0]).toMatchObject({
    question: QUESTION,
    artifact_files: [DOC_NAME],
  });
  expect(log.unexpected).toEqual([]);
});

/**
 * Shared text helpers (#256): one copy each of what used to be written
 * three to six times across the app.
 */
import { describe, expect, it } from "vitest";

import { ApiError } from "./api/client";
import { basename, countOf, errorMessage, pluralise } from "./text";

describe("pluralise / countOf", () => {
  it.each([
    [0, "files"],
    [1, "file"],
    [2, "files"],
  ])("%i → %s", (count, word) => {
    expect(pluralise(count, "file")).toBe(word);
    expect(countOf(count, "file")).toBe(`${count} ${word}`);
  });
});

describe("basename", () => {
  it.each([
    ["notes/home.md", "home.md"],
    ["home.md", "home.md"],
    ["C:\\docs\\plan.pdf", "plan.pdf"],
    ["folder/sub/", "sub"],
  ])("%s → %s", (path, name) => {
    expect(basename(path)).toBe(name);
  });
});

describe("errorMessage", () => {
  it("uses the server's detail, then any error's message, then the fallback", () => {
    expect(errorMessage(new ApiError("busy", 409, { detail: "busy" }), "x")).toBe("busy");
    expect(errorMessage(new Error("offline"), "x")).toBe("offline");
    expect(errorMessage(new Error(""), "fallback")).toBe("fallback");
    expect(errorMessage("thrown string", "fallback")).toBe("fallback");
  });
});

/**
 * Tests for the answer Markdown renderer (#253).
 *
 * Answers can quote Markdown that came from a hostile document. These cases
 * pin the rule: nothing in an answer makes the browser fetch a remote
 * resource (no `img`, `iframe`, media), only `http:`/`https:`/`mailto:`
 * links become anchors, and an anchor always shows where it really goes.
 * Ordinary Markdown must render exactly as before.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { SafeMarkdown } from "./SafeMarkdown";

afterEach(cleanup);

/** Render Markdown and return the wrapping element for DOM queries. */
function renderMarkdown(markdown: string): HTMLElement {
  const { container } = render(<SafeMarkdown>{markdown}</SafeMarkdown>);
  return container;
}

/** Elements that make the browser load a remote resource on render. */
const FETCHING_ELEMENTS = "img, picture, source, video, audio, iframe, object, embed";

describe("SafeMarkdown images", () => {
  it("renders a Markdown image as its alt text and URL, never an img", () => {
    const root = renderMarkdown("![status](http://127.0.0.1:9/tracking-pixel.png)");

    expect(root.querySelector(FETCHING_ELEMENTS)).toBeNull();
    expect(root).toHaveTextContent("status");
    expect(root).toHaveTextContent("http://127.0.0.1:9/tracking-pixel.png");
  });

  it("renders an image without alt text as its URL", () => {
    const root = renderMarkdown("![](https://cdn.example/a.png)");

    expect(root.querySelector("img")).toBeNull();
    expect(root).toHaveTextContent("https://cdn.example/a.png");
  });

  it("does not turn an image inside a link into an img", () => {
    const root = renderMarkdown("[![badge](https://img.example/b.svg)](https://example.com)");

    expect(root.querySelector("img")).toBeNull();
  });

  it("keeps raw HTML inert: no img, iframe or script element", () => {
    const root = renderMarkdown(
      [
        '<img src=x onerror="window.__xss = 1">',
        "",
        '<iframe src="http://127.0.0.1:9/frame"></iframe>',
        "",
        "<script>window.__xss = 1</script>",
        "",
        '<video src="http://127.0.0.1:9/v.mp4"></video>',
      ].join("\n"),
    );

    expect(root.querySelector(`${FETCHING_ELEMENTS}, script`)).toBeNull();
  });
});

describe("SafeMarkdown links", () => {
  it("opens an https link in a new tab without opener or referrer", () => {
    renderMarkdown("See the [router manual](https://docs.example.com/fritz).");

    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "https://docs.example.com/fritz");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
  });

  it("shows the real host when the link text is something else", () => {
    renderMarkdown("[your bank](http://evil.example/login)");

    const link = screen.getByRole("link");
    expect(link).toHaveTextContent("your bank (evil.example)");
  });

  it("shows the real host when the text names a different URL", () => {
    renderMarkdown("[https://bank.example](https://evil.example/login)");

    expect(screen.getByRole("link")).toHaveTextContent("https://bank.example (evil.example)");
  });

  it("adds no host when the text already is the URL or its host", () => {
    renderMarkdown(
      "<https://example.com/docs> and [example.com](https://example.com)",
    );

    const [autolink, hostLink] = screen.getAllByRole("link");
    expect(autolink).toHaveTextContent(/^https:\/\/example\.com\/docs$/);
    expect(hostLink).toHaveTextContent(/^example\.com$/);
  });

  it("shows the address next to a mailto link with other text", () => {
    renderMarkdown("[write to us](mailto:help@example.com)");

    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "mailto:help@example.com");
    expect(link).toHaveTextContent("write to us (help@example.com)");
  });

  it.each([
    ["javascript:", "[router manual](javascript:alert(1))"],
    ["data:", "[open](data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==)"],
    ["vbscript:", "[open](vbscript:msgbox)"],
    ["file:", "[notes](file:///etc/passwd)"],
    ["relative path", "[admin](/admin)"],
    ["fragment", "[top](#top)"],
  ])("renders a %s link as plain text, not an anchor", (_label, markdown) => {
    const root = renderMarkdown(markdown);

    expect(root.querySelector("a")).toBeNull();
    expect(screen.queryByRole("link")).toBeNull();
    // The words the document used are still there to read.
    expect(root.textContent).toMatch(/router manual|open|notes|admin|top/);
  });
});

describe("SafeMarkdown odd link input never throws", () => {
  it("shows a mailto link with a malformed escape as its raw address", () => {
    // decodeURIComponent("%zz@x") throws URIError; render must not.
    renderMarkdown("[mail](mailto:%zz@x)");

    const link = screen.getByRole("link");
    expect(link).toHaveAttribute("href", "mailto:%zz@x");
    expect(link).toHaveTextContent("mail (%zz@x)");
  });

  it("renders a mailto link with no address as plain text", () => {
    const root = renderMarkdown("[mail](mailto:)");

    expect(root.querySelector("a")).toBeNull();
    expect(root).toHaveTextContent("mail");
  });

  it.each([
    ["an empty href", "[empty]()"],
    ["a host-less https URL", "[nohost](https:)"],
    ["an https URL with an empty authority", "[nohost](https://)"],
    ["link text that is a malformed URL", "[http://%zz](https://example.com)"],
  ])("renders %s without throwing", (_label, markdown) => {
    expect(() => renderMarkdown(markdown)).not.toThrow();
  });

  it("renders a very long URL as one link with its host", () => {
    const long = `https://example.com/${"a".repeat(20_000)}`;
    renderMarkdown(`[long](${long})`);

    expect(screen.getByRole("link")).toHaveTextContent("long (example.com)");
  });
});

describe("SafeMarkdown ordinary Markdown", () => {
  it("renders lists, bold, inline code and code blocks as before", () => {
    const root = renderMarkdown(
      [
        "Steps:",
        "",
        "- **First** step",
        "- Second step",
        "",
        "1. one",
        "2. two",
        "",
        "Run `make setup` then:",
        "",
        "```bash",
        "make dev-be",
        "```",
        "",
        "> quoted",
        "",
        "## Heading",
      ].join("\n"),
    );

    expect(root.querySelectorAll("ul > li")).toHaveLength(2);
    expect(root.querySelectorAll("ol > li")).toHaveLength(2);
    expect(root.querySelector("strong")).toHaveTextContent("First");
    expect(root.querySelector("p code")).toHaveTextContent("make setup");
    expect(root.querySelector("pre > code")).toHaveTextContent("make dev-be");
    expect(root.querySelector("blockquote")).toHaveTextContent("quoted");
    expect(root.querySelector("h2")).toHaveTextContent("Heading");
  });
});

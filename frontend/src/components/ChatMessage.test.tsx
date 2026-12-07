/**
 * Tests for the assistant message's citation grid (#157).
 *
 * The backend returns one source per file. Conversations saved before
 * #157 stored one source per *chunk*, so the grid also merges repeats by
 * path when it renders a reloaded message: one card per file, best score
 * kept, passages summed.
 */
import "@testing-library/jest-dom/vitest";

import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import { ChatMessage } from "./ChatMessage";

afterEach(cleanup);

describe("ChatMessage sources", () => {
  it("renders one card per cited file, as returned", () => {
    render(
      <ChatMessage
        role="assistant"
        content="The approved budget is AUD 48,500."
        sources={[
          { file_path: "projects/atlas-migration.md", score: 0.64, passages: 3 },
          { file_path: "projects/atlas-retro.md", score: 0.52, passages: 2 },
        ]}
      />,
    );

    expect(screen.getAllByText(/% match/)).toHaveLength(2);
    expect(screen.getByText("3 passages")).toBeInTheDocument();
    expect(screen.getByText("2 passages")).toBeInTheDocument();
  });

  it("merges per-chunk sources from conversations saved before #157", () => {
    render(
      <ChatMessage
        role="assistant"
        content="Answer"
        sources={[
          { file_path: "projects/atlas-migration.md", score: 0.55 },
          { file_path: "projects/atlas-migration.md", score: 0.64 },
          { file_path: "projects/atlas-retro.md", score: 0.5 },
          { file_path: "projects/atlas-migration.md", score: 0.54 },
        ]}
      />,
    );

    const cards = screen.getAllByText(/% match/);
    expect(cards.map((c) => c.textContent)).toEqual(["64% match", "50% match"]);
    expect(screen.getByText("3 passages")).toBeInTheDocument();
  });

  it("renders no grid when there are no sources", () => {
    render(<ChatMessage role="assistant" content="Hi" sources={[]} />);

    expect(screen.queryByText(/% match/)).not.toBeInTheDocument();
  });
});

describe("ChatMessage streaming states (#167)", () => {
  it("marks a stopped answer and keeps its text", () => {
    render(<ChatMessage role="assistant" content="Partial answer" stopped />);

    expect(screen.getByText("Partial answer")).toBeInTheDocument();
    expect(screen.getByText("Stopped")).toBeInTheDocument();
  });

  it("shows a mid-stream error under the partial text", () => {
    render(
      <ChatMessage
        role="assistant"
        content="Half an"
        error="Please ensure Ollama is running."
      />,
    );

    expect(screen.getByText("Half an")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Please ensure Ollama is running.",
    );
  });

  it("marks a message that is still being written as busy", () => {
    const { container } = render(
      <ChatMessage role="assistant" content="Writing" streaming />,
    );

    expect(container.querySelector('[aria-busy="true"]')).not.toBeNull();
    expect(screen.queryByText("Stopped")).not.toBeInTheDocument();
  });
});

describe("ChatMessage answer Markdown (#253)", () => {
  it("renders an answer through the safe renderer: no img, link shows its host", () => {
    const { container } = render(
      <ChatMessage
        role="assistant"
        content={"![x](http://127.0.0.1:9/p.png) [your bank](https://evil.example/login)"}
      />,
    );

    expect(container.querySelector("img")).toBeNull();
    const link = screen.getByRole("link");
    expect(link).toHaveTextContent("your bank (evil.example)");
    expect(link).toHaveAttribute("rel", "noopener noreferrer nofollow");
  });
});

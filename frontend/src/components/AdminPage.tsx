/**
 * The owner's admin page (#185): everything the app stores, from inside
 * the app, behind the admin token.
 *
 * Reached only at `#admin` (see `Root.tsx`); nothing in the normal app
 * links here. The page starts locked and sends nothing until the owner
 * types the admin token and presses Unlock. `useAdmin` then probes
 * `GET /admin/stats`: a 404 means the server has the admin API off, a 401
 * means the token is wrong, and either keeps the page locked with plain
 * wording. There is deliberately no public "admin is on" flag, so the
 * routes keep hiding behind 404 for everyone without the token.
 *
 * Token handling (docs/security.md §8): the input is a password field with
 * autocomplete off; its value lives in component state until Unlock and in
 * `useAdmin`'s state after, never in storage or the URL (the form never
 * navigates). Lock, leaving `#admin` or reloading the tab forgets it.
 *
 * Sections: Overview, Conversations, Knowledge base, Sources, Traces
 * (read-only, `AdminSections.tsx`) and Actions (destructive, typed
 * confirmation, `AdminActions.tsx`). A conversation's answer links to its
 * trace and a trace back to its conversation.
 *
 * Styling uses theme tokens (`ui/styles`), so it reads as the same product
 * as the chat app: `dark` from `useSettings` only picks the Sun/Moon icon.
 */
import { Lock, Loader2, Moon, RefreshCw, Sparkles, Sun } from "lucide-react";
import { useState } from "react";
import type { FormEvent } from "react";
import { useAdmin } from "../hooks/useAdmin";
import type { UseAdminResult } from "../hooks/useAdmin";
import { useSettings } from "../hooks/useSettings";
import { AdminActions } from "./AdminActions";
import {
  ConversationsSection,
  KnowledgeSection,
  OverviewSection,
  SourcesSection,
  TracesSection,
} from "./AdminSections";
import { buttonClass, cardClass, cx, iconButtonClass, inputClass } from "./ui/styles";

/** Sections in nav order. */
const SECTIONS = ["Overview", "Conversations", "Knowledge base", "Sources", "Traces", "Actions"] as const;
type Section = (typeof SECTIONS)[number];

/** Text button in the header (Back to app, Lock). */
const HEADER_BUTTON = buttonClass("ghost", "sm");

/** The admin page: unlock form, then the sections. */
export default function AdminPage() {
  const { dark, toggleTheme } = useSettings();
  const admin = useAdmin();
  return (
    <div
      data-testid="admin-page"
      className="min-h-dvh w-full bg-surface text-text"
    >
      <div className="mx-auto max-w-5xl p-4 sm:p-6">
        <header className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <Sparkles size={18} className="shrink-0 text-accent-text" aria-hidden="true" />
            <h1 className="text-lg font-semibold">Personal Copilot admin</h1>
          </div>
          <div className="flex flex-wrap items-center gap-1">
            <a href="#" className={HEADER_BUTTON}>
              Back to app
            </a>
            <button type="button" onClick={toggleTheme} aria-label="Toggle theme" className={iconButtonClass("sm")}>
              {dark ? <Sun size={16} aria-hidden="true" /> : <Moon size={16} aria-hidden="true" />}
            </button>
            {admin.unlocked && (
              <>
                <button type="button" onClick={() => void admin.refresh()} aria-label="Refresh" className={iconButtonClass("sm")}>
                  <RefreshCw size={16} aria-hidden="true" />
                </button>
                <button type="button" onClick={admin.lock} className={HEADER_BUTTON}>
                  <Lock size={14} aria-hidden="true" />
                  Lock
                </button>
              </>
            )}
          </div>
        </header>
        {admin.unlocked ? <Unlocked admin={admin} /> : <UnlockForm admin={admin} />}
      </div>
    </div>
  );
}

/** The token form shown while locked. */
function UnlockForm({ admin }: { admin: UseAdminResult }) {
  const [typed, setTyped] = useState("");

  function submit(event: FormEvent) {
    // Never let the browser submit the form: a GET would put the token in the URL.
    event.preventDefault();
    void admin.unlock(typed);
  }

  return (
    <form
      onSubmit={submit}
      className={cx(cardClass(), "max-w-md space-y-3 p-5")}
    >
      <p className="text-sm text-text-muted">
        Type the admin token (the server's ADMIN_API_TOKEN). It stays in this tab's memory only and is
        forgotten when you lock, reload or leave the page.
      </p>
      {/* The label doubles as the panel heading (styled like a panel title;
          kept a <label> so the input's accessible name is unchanged). */}
      <label htmlFor="admin-token" className="block text-base font-semibold text-text">
        Admin token
      </label>
      <input
        id="admin-token"
        type="password"
        value={typed}
        onChange={(event) => setTyped(event.target.value)}
        autoComplete="off"
        spellCheck={false}
        autoFocus
        className={cx(inputClass(), "font-mono")}
      />
      {admin.error && (
        <p role="alert" className="text-sm text-danger">
          {admin.error}
        </p>
      )}
      <button
        type="submit"
        disabled={admin.checking || typed.trim() === ""}
        className={buttonClass("primary")}
      >
        {admin.checking && <Loader2 size={14} className="animate-spin" />}
        Unlock
      </button>
    </form>
  );
}

/** Section nav plus the open section. */
function Unlocked({ admin }: { admin: UseAdminResult }) {
  const [section, setSection] = useState<Section>("Overview");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null);
  const bound = admin.admin;
  if (bound === null || admin.stats === null) return null;
  const common = { admin: bound, describeError: admin.describeError };

  function tab(name: Section): string {
    const active = name === section;
    return cx(
      "rounded-md px-3 py-1.5 text-sm transition-colors duration-150",
      active ? "bg-accent-soft font-medium text-text" : "text-text-muted hover:bg-surface-hover",
    );
  }

  return (
    <>
      <nav aria-label="Admin sections" className="mb-4 flex flex-wrap gap-1">
        {SECTIONS.map((name) => (
          <button
            key={name}
            type="button"
            aria-current={name === section ? "page" : undefined}
            onClick={() => {
              setSection(name);
              // Re-read counts when going to Actions, so the dialog numbers are current.
              if (name === "Actions" || name === "Overview") void admin.refresh();
            }}
            className={tab(name)}
          >
            {name}
          </button>
        ))}
      </nav>
      {admin.error && (
        <p role="alert" className="mb-3 text-sm text-danger">
          {admin.error}
        </p>
      )}
      {section === "Overview" && <OverviewSection {...common} stats={admin.stats} wiki={admin.wiki} />}
      {section === "Conversations" && (
        <ConversationsSection
          {...common}
          selectedId={conversationId}
          onSelect={setConversationId}
          onOpenTrace={(id) => {
            setTraceId(id);
            setSection("Traces");
          }}
        />
      )}
      {section === "Knowledge base" && <KnowledgeSection {...common} />}
      {section === "Sources" && <SourcesSection sources={admin.sources} />}
      {section === "Traces" && (
        <TracesSection
          {...common}
          selectedId={traceId}
          onSelect={setTraceId}
          onOpenConversation={(id) => {
            setConversationId(id);
            setSection("Conversations");
          }}
        />
      )}
      {section === "Actions" && (
        <AdminActions {...common} stats={admin.stats} sources={admin.sources} onDone={admin.refresh} />
      )}
    </>
  );
}

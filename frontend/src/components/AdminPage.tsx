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
 */
import { Lock, Loader2, Moon, RefreshCw, Sun } from "lucide-react";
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

/** Sections in nav order. */
const SECTIONS = ["Overview", "Conversations", "Knowledge base", "Sources", "Traces", "Actions"] as const;
type Section = (typeof SECTIONS)[number];

/** Icon button class for the header. */
function iconButton(dark: boolean): string {
  return dark
    ? "inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-sm text-neutral-300 hover:bg-neutral-800"
    : "inline-flex items-center gap-1 rounded-md px-2 py-1.5 text-sm text-neutral-600 hover:bg-neutral-100";
}

/** The admin page: unlock form, then the sections. */
export default function AdminPage() {
  const { dark, toggleTheme } = useSettings();
  const admin = useAdmin();
  return (
    <div
      data-testid="admin-page"
      className={
        dark
          ? "min-h-dvh w-full bg-neutral-950 text-neutral-100"
          : "min-h-dvh w-full bg-white text-neutral-900"
      }
    >
      <div className="mx-auto max-w-5xl p-4 sm:p-6">
        <header className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <h1 className="text-lg font-semibold">Personal Copilot admin</h1>
          <div className="flex flex-wrap items-center gap-1">
            <a href="#" className={iconButton(dark)}>
              Back to app
            </a>
            <button type="button" onClick={toggleTheme} aria-label="Toggle theme" className={iconButton(dark)}>
              {dark ? <Sun size={16} /> : <Moon size={16} />}
            </button>
            {admin.unlocked && (
              <>
                <button type="button" onClick={() => void admin.refresh()} aria-label="Refresh" className={iconButton(dark)}>
                  <RefreshCw size={16} />
                </button>
                <button type="button" onClick={admin.lock} className={iconButton(dark)}>
                  <Lock size={16} />
                  Lock
                </button>
              </>
            )}
          </div>
        </header>
        {admin.unlocked ? <Unlocked admin={admin} dark={dark} /> : <UnlockForm admin={admin} dark={dark} />}
      </div>
    </div>
  );
}

/** The token form shown while locked. */
function UnlockForm({ admin, dark }: { admin: UseAdminResult; dark: boolean }) {
  const [typed, setTyped] = useState("");

  function submit(event: FormEvent) {
    // Never let the browser submit the form: a GET would put the token in the URL.
    event.preventDefault();
    void admin.unlock(typed);
  }

  return (
    <form
      onSubmit={submit}
      className={
        dark
          ? "max-w-md space-y-3 rounded-lg border border-neutral-800 p-4"
          : "max-w-md space-y-3 rounded-lg border border-neutral-200 p-4"
      }
    >
      <p className={dark ? "text-sm text-neutral-400" : "text-sm text-neutral-500"}>
        Type the admin token (the server's ADMIN_API_TOKEN). It stays in this tab's memory only and is
        forgotten when you lock, reload or leave the page.
      </p>
      <label htmlFor="admin-token" className="block text-sm font-medium">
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
        className={
          dark
            ? "w-full rounded-md border border-neutral-700 bg-neutral-900 px-3 py-1.5 text-sm"
            : "w-full rounded-md border border-neutral-300 bg-white px-3 py-1.5 text-sm"
        }
      />
      {admin.error && (
        <p role="alert" className="text-sm text-red-600">
          {admin.error}
        </p>
      )}
      <button
        type="submit"
        disabled={admin.checking || typed.trim() === ""}
        className={
          dark
            ? "inline-flex items-center gap-1 rounded-md bg-neutral-100 px-3 py-1.5 text-sm font-medium text-neutral-900 hover:bg-white disabled:opacity-50"
            : "inline-flex items-center gap-1 rounded-md bg-neutral-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-neutral-700 disabled:opacity-50"
        }
      >
        {admin.checking && <Loader2 size={14} className="animate-spin" />}
        Unlock
      </button>
    </form>
  );
}

/** Section nav plus the open section. */
function Unlocked({ admin, dark }: { admin: UseAdminResult; dark: boolean }) {
  const [section, setSection] = useState<Section>("Overview");
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [traceId, setTraceId] = useState<string | null>(null);
  const bound = admin.admin;
  if (bound === null || admin.stats === null) return null;
  const common = { admin: bound, dark, describeError: admin.describeError };

  function tab(name: Section): string {
    const active = name === section;
    if (dark) return active ? "rounded-md bg-neutral-800 px-3 py-1.5 text-sm font-medium" : "rounded-md px-3 py-1.5 text-sm text-neutral-400 hover:bg-neutral-900";
    return active ? "rounded-md bg-neutral-200 px-3 py-1.5 text-sm font-medium" : "rounded-md px-3 py-1.5 text-sm text-neutral-600 hover:bg-neutral-100";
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
        <p role="alert" className="mb-3 text-sm text-red-600">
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
      {section === "Sources" && <SourcesSection sources={admin.sources} dark={dark} />}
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

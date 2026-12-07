/**
 * The one Markdown renderer for model and document text (#253).
 *
 * An answer can quote Markdown straight out of a retrieved document, and a
 * hostile document can steer what the model prints (#252). Plain
 * `react-markdown` renders that Markdown as it comes, so two things leaked:
 *
 *   1. **Images.** `![x](http://host/pixel.png)` became a real `<img>`, and
 *      the browser fetched the URL the moment the answer rendered. Behind the
 *      Compose nginx CSP (`img-src 'self' data:`) the request is blocked, but
 *      the Vite dev server sends no CSP, so there a URL built from passage
 *      text left the machine without a click. Here no element that fetches a
 *      resource is ever produced: an image renders as its alt text and URL as
 *      plain text, so the reader still sees what the document said. The CSP
 *      stays as defence in depth.
 *   2. **Links.** Link text is whatever the document chose, so
 *      `[your bank](http://evil.example/login)` read as a trusted link. We
 *      keep links clickable (answers legitimately cite URLs from the user's
 *      own notes, and plain text would make every one of them copy-paste
 *      work) but never let the text hide the destination: when the text is
 *      not already the URL or its host, the real host follows it in
 *      brackets. Only `http:`, `https:` and `mailto:` become anchors; every
 *      other scheme (`javascript:`, `data:`, `file:`, ...) and every
 *      relative URL renders as the link's text alone. Anchors open in a new
 *      tab with `rel="noopener noreferrer nofollow"`: the opened page gets no
 *      handle on this window and no Referer naming the local app.
 *
 * Raw HTML in the Markdown stays inert: there is no `rehype-raw`, so tags
 * are never parsed into elements. `disallowedElements` drops the other
 * fetching elements anyway, in case a future plugin starts producing them.
 *
 * `ChatMessage` is today the only place that renders model or document text
 * as Markdown (the Indexed files and admin views show passages as plain
 * text). Any new Markdown view must use this component, not a bare
 * `ReactMarkdown`.
 */
import ReactMarkdown, { type Components, type ExtraProps } from "react-markdown";
import type { ComponentProps, ReactNode } from "react";

/** Schemes that may become a clickable link. */
const LINK_PROTOCOLS = new Set(["http:", "https:", "mailto:"]);

/**
 * Elements that would make the browser load a remote resource on render.
 * `img` is not listed: it is replaced by {@link ImageAsText} below, which
 * needs the element to reach the component map (disallowed elements are
 * removed before components run).
 */
const FETCHING_ELEMENTS = ["picture", "source", "video", "audio", "iframe", "object", "embed"];

/** Just enough of a hast node to read its text (avoids a direct `hast` dependency). */
interface HastLike {
  type: string;
  value?: string;
  children?: HastLike[];
}

/** Concatenate the text of a hast subtree: what the reader sees as the link text. */
function hastText(node: HastLike | undefined): string {
  if (!node) return "";
  if (node.type === "text") return node.value ?? "";
  return (node.children ?? []).map(hastText).join("");
}

/** A link the renderer will make clickable, with the label that names its destination. */
interface SafeLink {
  /** The href to put on the anchor (as parsed, so it cannot change meaning). */
  href: string;
  /** The host for `http(s)`, the address for `mailto:`; shown when the text differs. */
  destination: string;
}

/**
 * Decide whether `href` may become an anchor.
 *
 * Returns null for anything that is not an absolute `http:`, `https:` or
 * `mailto:` URL, including relative paths and fragments (they would point
 * into this app, which a document has no business linking to), and a
 * `mailto:` with no address. Never throws: every parse is guarded.
 * `URL.hostname` gives an internationalised host in its punycode (`xn--`)
 * form, so a look-alike Unicode host cannot pass as a familiar one.
 */
function safeLink(href: string | undefined): SafeLink | null {
  if (!href) return null;
  let url: URL;
  try {
    url = new URL(href); // throws on relative URLs: no base on purpose
  } catch {
    return null;
  }
  if (!LINK_PROTOCOLS.has(url.protocol)) return null;
  const destination = url.protocol === "mailto:" ? mailtoAddress(url.pathname) : url.hostname;
  // Nothing to name (`mailto:` with no address): not worth an anchor.
  if (!destination) return null;
  return { href: url.href, destination };
}

/**
 * The readable address of a `mailto:` URL. A malformed escape (`%zz`) makes
 * `decodeURIComponent` throw a URIError, which inside render would take the
 * whole message down; then the raw, undecoded address is shown instead.
 */
function mailtoAddress(pathname: string): string {
  try {
    return decodeURIComponent(pathname);
  } catch {
    return pathname;
  }
}

/**
 * True when the visible text already tells the truth about the destination:
 * it is the URL itself (an autolink, trailing slash aside) or exactly its
 * host / address. Anything else gets the destination appended.
 */
function textShowsDestination(text: string, link: SafeLink): boolean {
  const shown = text.trim().toLowerCase();
  if (!shown) return false;
  if (shown === link.destination.toLowerCase()) return true;
  try {
    return new URL(shown).href.toLowerCase() === link.href.toLowerCase();
  } catch {
    return false; // text is not a URL at all
  }
}

/** Props react-markdown passes to an `a` override. */
type AnchorProps = ComponentProps<"a"> & ExtraProps;

/** An anchor that shows where it goes, or the link's text alone if the scheme is not allowed. */
function SafeAnchor({ href, children, node }: AnchorProps): ReactNode {
  const link = safeLink(href);
  if (!link) return <>{children}</>;
  const showDestination = !textShowsDestination(hastText(node), link);
  return (
    <a href={link.href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
      {showDestination && ` (${link.destination})`}
    </a>
  );
}

/** Props react-markdown passes to an `img` override. */
type ImageProps = ComponentProps<"img"> & ExtraProps;

/**
 * An image as text: `[image: alt] url`. No `<img>`, so nothing is fetched.
 * `src` has already been through react-markdown's default URL filter, so a
 * `javascript:` or `data:` source arrives empty and only the alt text shows.
 */
function ImageAsText({ alt, src }: ImageProps): ReactNode {
  const label = alt ? `[image: ${alt}]` : "[image]";
  const source = typeof src === "string" ? src : "";
  return (
    <span className="text-text-muted">
      {label}
      {source && ` ${source}`}
    </span>
  );
}

/** Element overrides shared by every SafeMarkdown instance. */
const COMPONENTS: Components = { a: SafeAnchor, img: ImageAsText };

/** Props for {@link SafeMarkdown}. */
interface SafeMarkdownProps {
  /** Markdown from the model or a document: treated as untrusted. */
  children: string;
}

/** Render untrusted Markdown with no remote fetches and honest links. */
export function SafeMarkdown({ children }: SafeMarkdownProps) {
  return (
    <ReactMarkdown components={COMPONENTS} disallowedElements={FETCHING_ELEMENTS} unwrapDisallowed>
      {children}
    </ReactMarkdown>
  );
}

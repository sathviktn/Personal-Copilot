/**
 * Root switch: the normal app, or the owner's admin page at `#admin` (#185).
 *
 * Why a URL fragment and not a router: the app has one screen and no router
 * dependency, and the admin page needs only "its own address". A fragment
 * is the smallest way to get one:
 *
 * - it never reaches a server, so it needs no nginx or Vite route and
 *   cannot collide with the `/admin` API prefix the dev proxy forwards;
 * - it works the same from `npm run dev`, the nginx build and any static
 *   host, with no SPA fallback involved.
 *
 * The admin page is a lazy import, so the normal app neither downloads its
 * code nor renders anything that links to it: nothing in `App` knows the
 * page exists. Leaving `#admin` unmounts the page, which also drops the
 * typed token held in its state.
 */
import { Suspense, lazy, useEffect, useState } from "react";
import App from "./App";

/** The admin page's address, as a URL fragment. */
export const ADMIN_HASH = "#admin";

const AdminPage = lazy(() => import("./components/AdminPage"));

/** Render the app, or the admin page while the URL fragment is `#admin`. */
export function Root() {
  const [hash, setHash] = useState(() => window.location.hash);

  useEffect(() => {
    const onChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onChange);
    return () => window.removeEventListener("hashchange", onChange);
  }, []);

  if (hash === ADMIN_HASH) {
    return (
      <Suspense fallback={null}>
        <AdminPage />
      </Suspense>
    );
  }
  return <App />;
}

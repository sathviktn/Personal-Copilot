/**
 * Read the server's chunking defaults once (`GET /ingest/defaults`, #160).
 *
 * The Settings page shows these as the placeholder for blank chunk fields
 * and uses them to decide whether a typed value is really an override. They
 * come from the backend rather than a frontend constant so `CHUNK_SIZE` /
 * `CHUNK_OVERLAP` stay the single source of truth.
 */
import { useEffect, useState } from "react";
import { api } from "../api/client";

/** Server chunking defaults in characters, camel-cased for the UI. */
export interface ChunkDefaults {
  chunkSize: number;
  chunkOverlap: number;
}

/**
 * Fetch the defaults on mount.
 *
 * @returns The defaults, or `null` while loading or if the request failed
 *   (the page then says "Server default" without a number).
 */
export function useIngestDefaults(): ChunkDefaults | null {
  const [defaults, setDefaults] = useState<ChunkDefaults | null>(null);

  useEffect(() => {
    let cancelled = false;
    api
      .ingestDefaults()
      .then((body) => {
        if (!cancelled) setDefaults({ chunkSize: body.chunk_size, chunkOverlap: body.chunk_overlap });
      })
      .catch(() => {
        // Not fatal: blank fields still mean "server default".
      });
    // Guard against setting state after the page unmounts.
    return () => {
      cancelled = true;
    };
  }, []);

  return defaults;
}

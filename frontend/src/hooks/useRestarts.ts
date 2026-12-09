import { useState } from "react";

/**
 * How many times a finished run has started again (retry or reopen), seen as its finish
 * time changing. Its event stream has closed by then, so the view remounts to follow it.
 */
export function useRestarts(finishedAt: string | null | undefined): number {
  const [seen, setSeen] = useState({ finishedAt: null as string | null, restarts: 0 });
  // undefined: the run is still loading.
  if (finishedAt !== undefined && finishedAt !== seen.finishedAt) {
    setSeen({ finishedAt, restarts: seen.restarts + (seen.finishedAt === null ? 0 : 1) });
  }
  return seen.restarts;
}

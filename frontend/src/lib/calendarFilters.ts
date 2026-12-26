// The calendar's filters: read from the URL, applied to the entries on the
// page. Only the Sonarr ones (`arr`) are applied by the backend. No text in
// here, so it can be tested without the translations.

export interface CalendarFilters {
  arr: string[];
  collection: string;
  watch: string;
  rated: string;
  source: string;
}

interface CalendarFlags {
  collected: boolean;
  watched: boolean;
  rated?: boolean;
  from_watchlist?: boolean;
}

export function readCalendarFilters(params: URLSearchParams): CalendarFilters {
  // An unknown value (hand-edited URL) is no filter, so it must not show a chip.
  const one = (key: string, known: string[]) => {
    const value = params.get(key) ?? "";
    return known.includes(value) ? value : "";
  };
  return {
    arr: ["in", "monitored"].filter((value) => params.getAll("arr").includes(value)),
    collection: one("collection", ["in", "out"]),
    watch: one("watch", ["watched", "unwatched"]),
    rated: one("rated", ["rated", "unrated"]),
    source: one("source", ["tracked", "watchlist"]),
  };
}

export function matchesCalendarFilters(entry: CalendarFlags, filters: CalendarFilters): boolean {
  const { collection, watch, rated, source } = filters;
  return (!collection || entry.collected === (collection === "in"))
    && (!watch || entry.watched === (watch === "watched"))
    && (!rated || !!entry.rated === (rated === "rated"))
    && (!source || !!entry.from_watchlist === (source === "watchlist"));
}

export const HIDE_DONE = { collection: "out", watch: "unwatched", rated: "unrated" };

/** The current filters plus "hide done", or null when that is already on. */
export function hideDoneHref(params: URLSearchParams): string | null {
  const next = new URLSearchParams(params);
  for (const [key, value] of Object.entries(HIDE_DONE)) next.set(key, value);
  return next.toString() === new URLSearchParams(params).toString() ? null : `/calendar?${next}`;
}

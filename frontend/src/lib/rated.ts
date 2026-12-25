import { m } from "../paraglide/messages.js";

// The "Rated by Me" filter: does the title have an own rating? Shared by the
// Explore and Collection pages for movies and shows.
export type Rated = "rated" | "unrated";

export function parseRated(url: URL): Rated | undefined {
  const value = url.searchParams.get("rated");
  return value === "rated" || value === "unrated" ? value : undefined;
}

export function ratedSection(rated: Rated | undefined) {
  return {
    key: "rated", label: m.filter_rated_by_me(), multi: false,
    options: [{ value: "rated", label: m.filter_rated_option() }, { value: "unrated", label: m.filter_not_rated_option() }],
    selected: rated ? [rated] : [],
  };
}

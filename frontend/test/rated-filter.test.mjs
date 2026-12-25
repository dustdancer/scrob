import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

const source = (file) => readFile(new URL(`../src/${file}`, import.meta.url), "utf8");

for (const page of ["movies.astro", "shows.astro", "collection/movies.astro", "collection/shows.astro"]) {
  test(`${page} sends, keeps and shows the rated filter`, async () => {
    const text = await source(`pages/${page}`);
    assert.match(text, /const rated = parseRated\(Astro\.url\)/);
    assert.match(text, /\.\.\.\([^)]*rated \? \{ rated \} : \{\}\)/);
    assert.match(text, /if \(rated\) baseParams\.set\("rated", rated\)/);
    assert.match(text, /myRatingRange,\n\s*ratedSection\(rated\),/);
    if (page.startsWith("collection/")) assert.match(text, /const hasFilters = .*!!rated/);
  });
}

test("only the two known values are read from the URL, and one can be picked", async () => {
  const text = await source("lib/rated.ts");
  assert.match(text, /value === "rated" \|\| value === "unrated" \? value : undefined/);
  assert.match(text, /multi: false/);
});

test("the API client exposes rated to the movie, show and explore requests", async () => {
  assert.equal(((await source("lib/api.ts")).match(/rated\?: Rated/g) ?? []).length, 3);
});

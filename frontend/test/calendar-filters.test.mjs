import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
import test from "node:test";
import { HIDE_DONE, hideDoneHref, matchesCalendarFilters, readCalendarFilters } from "../src/lib/calendarFilters.ts";

const params = (qs) => new URLSearchParams(qs);
const entry = (flags = {}) => ({ collected: false, watched: false, rated: false, from_watchlist: false, ...flags });
const keeps = (qs, flags) => matchesCalendarFilters(entry(flags), readCalendarFilters(params(qs)));

test("each filter keeps its own side only", () => {
  for (const [yes, no, flag] of [
    ["collection=in", "collection=out", "collected"],
    ["watch=watched", "watch=unwatched", "watched"],
    ["rated=rated", "rated=unrated", "rated"],
    ["source=watchlist", "source=tracked", "from_watchlist"],
  ]) {
    assert.equal(keeps(yes, { [flag]: true }), true);
    assert.equal(keeps(yes), false);
    assert.equal(keeps(no, { [flag]: true }), false);
    assert.equal(keeps(no), true);
  }
});

test("unknown values are ignored, so they neither filter nor show a chip", () => {
  assert.deepEqual(readCalendarFilters(params("collection=x&watch=x&rated=x&source=x&arr=x")),
    { arr: [], collection: "", watch: "", rated: "", source: "" });
  assert.deepEqual(readCalendarFilters(params("arr=in&arr=monitored&arr=in")).arr, ["in", "monitored"]);
});

test("entries without the optional flags count as not rated and not from the watchlist", () => {
  const bare = { collected: false, watched: false };
  const has = (qs) => matchesCalendarFilters(bare, readCalendarFilters(params(qs)));
  assert.deepEqual([has("rated=unrated"), has("source=tracked"), has("rated=rated"), has("source=watchlist")], [true, true, false, false]);
});

test("hide done drops watched, rated and collected episodes and keeps the other filters", () => {
  const href = hideDoneHref(params("arr=in&watch=watched"));
  const got = new URL(href, "http://x").searchParams;
  assert.deepEqual(got.getAll("watch"), ["unwatched"]);
  assert.equal(got.get("arr"), "in");
  const qs = params(HIDE_DONE).toString();
  assert.equal(keeps(qs), true);
  for (const flag of ["watched", "rated", "collected"]) assert.equal(keeps(qs, { [flag]: true }), false);
  assert.equal(hideDoneHref(got), null, "already on: no button");
});

// The inline script of FilterMemory.astro, run against small stand-ins.
const component = await readFile(new URL("../src/components/FilterMemory.astro", import.meta.url), "utf8");
const script = component.match(/<script is:inline[^>]*>([\s\S]*?)<\/script>/)[1];

function store(initial = {}, broken = false) {
  const data = { ...initial };
  const guard = () => { if (broken) throw new Error("blocked"); };
  return { data,
    getItem: (k) => { guard(); return data[k] ?? null; },
    setItem: (k, v) => { guard(); data[k] = String(v); },
    removeItem: (k) => { guard(); delete data[k]; } };
}

function visit({ search = "", referrer = "", type = "navigate", local = store(), session = store() }) {
  const went = [], attributes = [];
  const location = { pathname: "/calendar", origin: "http://x", search,
    replace: (to) => went.push(to), set href(to) { went.push(to); } };
  const window = {};
  vm.runInNewContext(script, { key: "filters:1:calendar", allowed: ["watch", "arr"], URL, URLSearchParams, location, window,
    performance: { getEntriesByType: () => [{ type }] },
    localStorage: local, sessionStorage: session,
    document: { referrer, documentElement: { setAttribute: (n) => attributes.push(n) } } });
  return { went, attributes, saved: local.data["filters:1:calendar"], storage: local, session, window };
}
const saved = () => store({ "filters:1:calendar": "watch=unwatched" });

test("a filter set on the page is remembered, without foreign params", () => {
  assert.equal(visit({ search: "?arr=in&arr=monitored&utm=1", referrer: "http://x/calendar" }).saved, "arr=in&arr=monitored");
});

test("coming back from another page restores the filters and says so until they change", () => {
  const first = visit({ referrer: "http://x/show/1", local: saved() });
  assert.deepEqual(first.went, ["/calendar?watch=unwatched"]);
  const second = visit({ search: "?watch=unwatched", referrer: "http://x/calendar", local: first.storage, session: first.session });
  assert.deepEqual(second.attributes, ["data-filters-restored"]);
  assert.deepEqual(second.went, []);
  const reloaded = visit({ search: "?watch=unwatched", type: "reload", local: first.storage, session: first.session });
  assert.deepEqual(reloaded.attributes, ["data-filters-restored"]);
  const changed = visit({ search: "?arr=in", referrer: "http://x/calendar", local: first.storage, session: first.session });
  assert.deepEqual(changed.attributes, []);
  const same = visit({ search: "?watch=unwatched", referrer: "http://x/calendar", local: first.storage, session: first.session });
  assert.deepEqual(same.attributes, []);
});

test("clearing the filters on the page forgets them", () => {
  const got = visit({ referrer: "http://x/calendar?watch=unwatched", local: saved() });
  assert.deepEqual(got.went, []);
  assert.equal(got.saved, undefined);
});

test("a link with filters from elsewhere does not replace the remembered ones", () => {
  for (const referrer of ["http://x/", "http://other/calendar", ""]) {
    assert.equal(visit({ search: "?arr=in", referrer, local: saved() }).saved, "watch=unwatched");
  }
});

test("after clearing, setting the same filters again is not announced as restored", () => {
  const first = visit({ referrer: "http://x/show/1", local: saved() });
  const same = { local: first.storage, session: first.session, referrer: "http://x/calendar" };
  visit(same);
  assert.deepEqual(visit({ ...same, search: "?watch=unwatched" }).attributes, []);
});

test("a reload or the back button neither saves, forgets nor restores", () => {
  for (const type of ["reload", "back_forward"]) for (const referrer of ["http://x/calendar", "http://x/"]) {
    const filtered = visit({ search: "?arr=in", referrer, type, local: saved() });
    assert.equal(filtered.saved, "watch=unwatched");
    const plain = visit({ referrer, type, local: saved() });
    assert.equal(plain.saved, "watch=unwatched");
    assert.deepEqual(plain.went, []);
  }
});

test("the reset button calls the page's memory", async () => {
  const hint = await readFile(new URL("../src/components/FilterMemoryHint.astro", import.meta.url), "utf8");
  let click, resets = 0;
  vm.runInNewContext(hint.match(/<script is:inline>([\s\S]*?)<\/script>/)[1], {
    window: { resetFilterMemory: () => resets++ },
    document: { querySelector: (s) => s === "[data-filter-memory-reset]" ? { addEventListener: (_, fn) => { click = fn; } } : null },
  });
  click();
  assert.equal(resets, 1);
  assert.match(hint, /<button type="button" data-filter-memory-reset/);
});

test("filters are stored per account", () => {
  assert.match(component, /const key = `filters:\$\{Astro\.locals\.user\?\.id \?\? "anonymous"\}:\$\{page\}`;/);
});

test("an old remembered value the page no longer owns is not restored", () => {
  assert.deepEqual(visit({ local: store({ "filters:1:calendar": "gone=1" }) }).went, []);
});

test("reset forgets the filters and opens the plain page", () => {
  const got = visit({ search: "?watch=unwatched", referrer: "http://x/calendar", local: saved() });
  got.window.resetFilterMemory();
  assert.equal(got.storage.data["filters:1:calendar"], undefined);
  assert.deepEqual(got.went, ["/calendar"]);
});

test("blocked browser storage never breaks the page", () => {
  assert.deepEqual(visit({ local: store({}, true), session: store({}, true) }).went, []);
  assert.deepEqual(visit({ search: "?watch=unwatched", referrer: "http://x/calendar", local: store({}, true), session: store({}, true) }).went, []);
});

test("the calendar page wires panel, chips and memory to the same sections", async () => {
  const page = await readFile(new URL("../src/pages/calendar.astro", import.meta.url), "utf8");
  assert.match(page, /<FilterMemory slot="head" page="calendar" allowed=\{Object\.keys\(filters\)\}/);
  assert.match(page, /<ActiveFilterChips sections=\{sections\}/);
  assert.match(page, /entries \?\? \[\]\)\.filter\(\(e\) => matchesCalendarFilters\(e, filters\)\)/);
  assert.match(page, /const hasFilters = !!\(arr\.length \|\| collection \|\| watch \|\| rated \|\| source\)/);
  assert.match(page, /sonarrConfigured \|\| arr\.length \? \[\{/);
  assert.match(page, /ratedSection\(parseRated\(Astro\.url\)\),/);
  assert.match(page, /\{hideDone && \(\s*<a href=\{hideDone\}/);
  assert.match(page, /<FilterMemoryHint \/>/);
  assert.match(page, /sections=\{sections\}\n\s*\/>/);
  const base = await readFile(new URL("../src/layouts/Base.astro", import.meta.url), "utf8");
  assert.match(base, /<slot name="head" \/>\n<\/head>/);
});

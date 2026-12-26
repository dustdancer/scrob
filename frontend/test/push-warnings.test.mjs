// Needs src/paraglide, which "npm run build" generates.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";

import { groupPushWarnings, pushActionLabel, pushResultLabel, splitPushWarnings } from "../src/lib/pushWarnings.ts";

const ep = (series, extra = {}) => ({
  type: "watched_lookup_failed", media_type: "episode", series_name: series, title: "Ep", ...extra,
});

test("separates real push failures from titles the server doesn't have", () => {
  const failed = { type: "push_failed", media_type: "movie", title: "Heat", action: "rating", reason: "HTTP 500" };
  const { failed: f, notFound: n } = splitPushWarnings([ep("Lost"), failed, { type: "other" }]);
  assert.deepEqual(f, [failed]);
  assert.equal(n.length, 1);
});

test("groups episodes per series, action and reason", () => {
  const { groups, standalone } = groupPushWarnings([
    ep("Lost"), ep("Lost"), ep("Lost", { reason: "other" }), ep("Dark"),
    { type: "watched_lookup_failed", media_type: "movie", title: "Heat" },
  ]);
  assert.deepEqual(groups.map((g) => [g.series, g.count, g.reason]), [
    ["Lost", 2, "Not found on this server"],
    ["Lost", 1, "other"],
    ["Dark", 1, "Not found on this server"],
  ]);
  assert.equal(standalone.length, 1);
});

test("season actions read as season rating", () => {
  assert.equal(pushActionLabel("season_rating"), "season rating");
  assert.equal(pushActionLabel("watched"), "watched");
  assert.equal(pushActionLabel(undefined), "");
});

test("the job line names titles that are not on the server, apart from failures", () => {
  assert.equal(pushResultLabel({ succeeded: 3, failed: 1, not_found: 672 }), "3 ok, 1 failed, 672 not on this server");
  assert.equal(pushResultLabel({ succeeded: 3, failed: 1, not_found: 0 }), "3 ok, 1 failed");
  assert.equal(pushResultLabel({}), "0 ok, 0 failed");
});

test("the Connections page uses the shared split for its banners", async () => {
  const page = await readFile(new URL("../src/pages/connections.astro", import.meta.url), "utf8");
  assert.match(page, /const \{ failed: failedWarnings, notFound: notFoundWarnings \} = splitPushWarnings\(lookupWarnings\)/);
  assert.doesNotMatch(page, /m\.conn_ok_failed\(/);
  // Both banners stay open when the warnings are loaded again.
  assert.match(page, /for \(const id of \[detailsId, lookupDetailsId, `\$\{lookupDetailsId\}-notfound`\]\)/);
});

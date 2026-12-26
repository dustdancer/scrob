// Full-push warnings on the Connections page (#300/#400). Titles the server
// simply doesn't have (watched_lookup_failed) are expected with a partial
// library and can run into the thousands, so they are shown apart from real
// push failures (push_failed) - grey and collapsed instead of amber.

import { m } from "../paraglide/messages.js";

export type PushWarning = {
  type?: string;
  title?: string | null;
  media_type?: string | null;
  series_name?: string | null;
  action?: string;
  reason?: string;
};

export type PushWarningGroup = { series: string; count: number; reason: string; action: string };

// A value, not a text: marks groups without a reason of their own.
export const NOT_FOUND_REASON = "Not found on this server";

/** The reason as shown: our own default is translated, the backend's texts stay as sent. */
export function pushReasonLabel(reason?: string): string {
  return reason === undefined || reason === NOT_FOUND_REASON ? m.conn_not_found_on_this_server() : reason;
}

export function pushActionLabel(action?: string): string {
  if (!action) return "";
  if (action.startsWith("season")) return m.conn_push_action_season_rating();
  if (action === "watched") return m.conn_push_action_watched();
  if (action === "rating") return m.conn_push_action_rating();
  return action;
}

export function splitPushWarnings(warnings: PushWarning[]): { failed: PushWarning[]; notFound: PushWarning[] } {
  return {
    failed: warnings.filter((w) => w.type === "push_failed"),
    notFound: warnings.filter((w) => w.type === "watched_lookup_failed"),
  };
}

// Episodes collapse into one row per series + action + reason; one row per
// episode made the panel unusable (#400). Everything else stays a row.
export function groupPushWarnings(warnings: PushWarning[]): { groups: PushWarningGroup[]; standalone: PushWarning[] } {
  const grouped = new Map<string, PushWarningGroup>();
  const standalone: PushWarning[] = [];
  for (const w of warnings) {
    if (w.media_type === "episode" && w.series_name) {
      const action = pushActionLabel(w.action);
      const key = `${w.series_name}\u0000${action}\u0000${w.reason ?? ""}`;
      const existing = grouped.get(key);
      if (existing) existing.count++;
      else grouped.set(key, { series: w.series_name, count: 1, reason: w.reason ?? NOT_FOUND_REASON, action });
    } else {
      standalone.push(w);
    }
  }
  return { groups: [...grouped.values()], standalone };
}

/** Result line of a finished push. Titles the server doesn't have are no failures, but not silent either. */
export function pushResultLabel(stats: { succeeded?: number; failed?: number; not_found?: number }): string {
  const ok = stats.succeeded ?? 0;
  const failed = stats.failed ?? 0;
  const missing = stats.not_found ?? 0;
  return missing > 0 ? m.conn_ok_failed_missing({ ok, failed, missing }) : m.conn_ok_failed({ ok, failed });
}

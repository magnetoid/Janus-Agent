/** Where the guide to each dashboard page is, in the docs. */
const GUIDES = "user-guide/dashboard";

/** The pages that have a guide, by their address. A Python test holds this
 *  against the routes: tests/janus_cli/test_dashboard_docs.py. */
const PAGES = new Set([
  "sessions", "chat", "analytics", "logs", "cron", "skills", "learning", "webhooks", "channels",
  "pairing", "mcp", "plugins", "models", "profiles", "config", "env", "system", "docs",
]);

/** The doc id of the guide to the page at `pathname`; the overview for a
 *  page that has none, such as a plugin's. */
export function helpDocId(pathname: string): string {
  const page = pathname.split("/")[1] ?? "";
  return `${GUIDES}/${PAGES.has(page) ? page : "index"}`;
}

interface KeyPress {
  key: string;
  altKey: boolean;
  ctrlKey: boolean;
  metaKey: boolean;
  target: EventTarget | null;
}

/** Whether a key press asks for help: `?` on its own, and not while typing
 *  into a field or the chat's terminal. */
export function isHelpKey(event: KeyPress): boolean {
  if (event.key !== "?" || event.altKey || event.ctrlKey || event.metaKey) return false;
  const target = event.target as {
    closest?: (selector: string) => unknown;
    isContentEditable?: boolean;
  } | null;
  if (target?.isContentEditable) return false;
  return !target?.closest?.('input, textarea, select, [role="textbox"], .xterm');
}

import { useI18n } from "@/i18n";
import { Skeleton } from "@/components/ui/skeleton";
import { cn } from "@/lib/utils";

import type { useDocsSearch } from "./use-docs-search";

interface DocsSearchResultsProps {
  activeId?: string | null;
  onPick: (id: string, anchor: string) => void;
  search: ReturnType<typeof useDocsSearch>;
}

/** What a docs search found: the page, where it sits, and the line. */
export function DocsSearchResults({ activeId, onPick, search }: DocsSearchResultsProps) {
  const { t } = useI18n();
  const { failed, query, results, searching } = search;

  if (failed) {
    return <p className="px-2 py-3 text-sm text-text-tertiary">{t.docs.failedTitle}</p>;
  }
  if (results === null) {
    return (
      <div className="flex flex-col gap-2 p-2" aria-busy="true">
        <Skeleton className="h-10" />
        <Skeleton className="h-10" />
        <Skeleton className="h-10" />
      </div>
    );
  }
  if (results.length === 0 && !searching) {
    return (
      <p role="status" className="px-2 py-3 text-sm text-text-tertiary">
        {t.docs.noMatches.replace("{query}", query)}
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-0.5" aria-busy={searching}>
      {results.map((hit) => (
        <li key={hit.id}>
          <button
            type="button"
            aria-current={hit.id === activeId ? "page" : undefined}
            onClick={() => onPick(hit.id, hit.anchor)}
            className={cn(
              "flex w-full min-w-0 cursor-pointer flex-col gap-0.5 rounded-md px-2 py-1.5 text-left text-sm outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring",
              hit.id === activeId && "bg-accent",
            )}
          >
            <span className="w-full truncate font-medium text-foreground">{hit.label}</span>
            <span className="w-full truncate text-xs text-text-tertiary">
              {hit.heading || hit.trail.join(" / ")}
            </span>
            <span className="line-clamp-2 text-xs text-text-secondary">
              <Marked text={hit.snippet} query={query} />
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

/** `text` with the words of `query` picked out. */
function Marked({ query, text }: { query: string; text: string }) {
  const words = query.split(/\s+/).filter(Boolean).map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  if (words.length === 0) return text;
  // A capturing split puts the matches at the odd places.
  return text.split(new RegExp(`(${words.join("|")})`, "gi")).map((part, i) =>
    i % 2 ? (
      <mark key={i} className="bg-transparent font-medium text-primary">
        {part}
      </mark>
    ) : (
      part
    ),
  );
}

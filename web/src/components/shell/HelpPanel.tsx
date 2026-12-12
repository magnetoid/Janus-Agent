import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { ArrowLeft, BookOpen, FileQuestion, Search, TriangleAlert, X } from "lucide-react";

import { DocArticle } from "@/components/docs/DocArticle";
import { DocsSearchResults } from "@/components/docs/DocsSearchResults";
import { useDocsSearch } from "@/components/docs/use-docs-search";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { DocsPageResponse } from "@/lib/api";
import { helpDocId, isHelpKey } from "@/lib/help";

interface HelpPanelProps {
  /** A narrow window: the panel covers the page instead of sitting beside it. */
  narrow: boolean;
  onOpenChange: (open: boolean) => void;
  open: boolean;
}

/**
 * The guide to the page on screen, beside it so the steps can be followed
 * while reading. Opens from the top bar or with `?`, follows the reader from
 * page to page, and can search and show any other page of the docs.
 */
export function HelpPanel({ narrow, onOpenChange, open }: HelpPanelProps) {
  const { t } = useI18n();

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (!isHelpKey(event)) return;
      event.preventDefault();
      onOpenChange(!open);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onOpenChange, open]);

  const close = () => onOpenChange(false);
  const title = t.help?.title ?? "Help";

  if (narrow) {
    return (
      <Sheet open={open} onOpenChange={onOpenChange}>
        <SheetContent side="right" className="w-[min(26rem,94vw)]">
          <SheetTitle className="sr-only">{title}</SheetTitle>
          <HelpContent onClose={close} title={title} />
        </SheetContent>
      </Sheet>
    );
  }
  if (!open) return null;
  return (
    <aside
      id="help-panel"
      aria-label={title}
      className="relative z-2 flex h-dvh w-[25rem] shrink-0 flex-col border-l border-sidebar-border bg-sidebar"
      onKeyDown={(event) => {
        if (event.key === "Escape") close();
      }}
    >
      <HelpContent onClose={close} title={title} />
    </aside>
  );
}

interface Place {
  anchor: string;
  id: string;
}

function HelpContent({ onClose, title }: { onClose: () => void; title: string }) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const guide = helpDocId(pathname);

  const [query, setQuery] = useState("");
  const search = useDocsSearch(query);
  // Where the reader went from a guide. It belongs to that guide, so moving
  // to another dashboard page shows the new page's own.
  const [visit, setVisit] = useState<(Place & { from: string }) | null>(null);
  const away = visit?.from === guide ? visit : null;
  const place: Place = away ?? { anchor: "", id: guide };

  const [loaded, setLoaded] = useState<{ id: string; page: DocsPageResponse | null; missing: boolean } | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [article, setArticle] = useState<HTMLElement | null>(null);
  const scrollerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let stale = false;
    api
      .getDocsPage(place.id)
      .then((page) => {
        if (!stale) setLoaded({ id: place.id, missing: false, page });
      })
      .catch((error: unknown) => {
        const missing = error instanceof Error && error.message.startsWith("404:");
        if (!stale) setLoaded({ id: place.id, missing, page: null });
      });
    return () => {
      stale = true;
    };
  }, [place.id, attempt]);

  const current = loaded?.id === place.id ? loaded : null;
  const html = current?.page?.html;

  useEffect(() => {
    if (!article || html === undefined) return;
    const target = place.anchor ? article.querySelector(`#${CSS.escape(place.anchor)}`) : null;
    if (target) target.scrollIntoView({ block: "start" });
    else scrollerRef.current?.scrollTo({ top: 0 });
  }, [article, html, place.anchor]);

  const go = useCallback(
    (id: string, anchor: string) => {
      setQuery("");
      setVisit({ anchor, from: guide, id });
    },
    [guide],
  );
  const onSection = (anchor: string) => {
    article?.querySelector(`#${CSS.escape(anchor)}`)?.scrollIntoView({ block: "start" });
  };

  const searchLabel = t.help?.search ?? "Search the documentation";

  return (
    <>
      <div className="flex h-[var(--topbar-height)] shrink-0 items-center gap-2 border-b border-border pl-4 pr-2">
        <h2 className="min-w-0 flex-1 truncate font-display text-[1.3125rem] leading-none text-foreground">{title}</h2>
        <Button
          ghost
          size="icon"
          onClick={onClose}
          aria-label={t.common.close}
          className="size-8 shrink-0 text-text-tertiary hover:text-foreground"
        >
          <X />
        </Button>
      </div>

      <div className="relative shrink-0 px-3 pt-3">
        <Search className="pointer-events-none absolute left-5.5 top-1/2 mt-1.5 size-4 -translate-y-1/2 text-text-tertiary" />
        <Input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={searchLabel}
          aria-label={searchLabel}
          className="pl-8"
        />
      </div>

      <div ref={scrollerRef} className="min-h-0 flex-1 overflow-y-auto px-4 py-4">
        {search.query ? (
          <DocsSearchResults search={search} onPick={go} />
        ) : (
          <>
            {away && (
              <Button ghost size="sm" className="-ml-2 mb-3" onClick={() => setVisit(null)}>
                <ArrowLeft />
                {t.help?.back ?? "Back to this page's guide"}
              </Button>
            )}
            {current === null ? (
              <div className="flex flex-col gap-3" aria-busy="true">
                <Skeleton className="h-7 w-1/2" />
                <Skeleton className="h-4 w-full" />
                <Skeleton className="h-4 w-5/6" />
                <Skeleton className="mt-3 h-24 w-full" />
              </div>
            ) : html !== undefined ? (
              <DocArticle
                className="docs-prose-compact"
                html={html}
                onElement={setArticle}
                onOpenDoc={go}
                onSection={onSection}
              />
            ) : current.missing ? (
              <EmptyState
                icon={FileQuestion}
                title={t.help?.unavailable ?? "There is no guide to show here"}
                description={t.docs.unavailableBody}
              />
            ) : (
              <EmptyState
                icon={TriangleAlert}
                title={t.docs.failedTitle}
                action={
                  <Button outlined size="sm" onClick={() => setAttempt((n) => n + 1)}>
                    {t.docs.retry}
                  </Button>
                }
              />
            )}
          </>
        )}
      </div>

      <div className="shrink-0 border-t border-border px-4 py-3">
        <Link
          to={`/docs?page=${place.id}${place.anchor ? `#${place.anchor}` : ""}`}
          // The page shows the same text; a sheet left open would cover it.
          onClick={onClose}
          className="inline-flex items-center gap-1.5 rounded-md text-sm font-medium text-primary underline-offset-4 outline-none hover:underline focus-visible:ring-2 focus-visible:ring-ring"
        >
          <BookOpen className="size-3.5" />
          {t.help?.openInDocs ?? "Open in Documentation"}
        </Link>
      </div>
    </>
  );
}

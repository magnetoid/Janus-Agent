import { useEffect, useState } from "react";

import { api } from "@/lib/api";
import type { DocsSearchResult } from "@/lib/api";

interface Answer {
  failed: boolean;
  query: string;
  results: DocsSearchResult[];
}

/**
 * Full-text search of the docs, a moment after typing stops. `results` is
 * null until the first answer; while a longer query is on its way the
 * previous answer stays, so the list does not flicker.
 */
export function useDocsSearch(typed: string) {
  const query = typed.trim();
  const [answer, setAnswer] = useState<Answer | null>(null);

  useEffect(() => {
    if (!query) return;
    let stale = false;
    const timer = setTimeout(() => {
      api
        .searchDocs(query)
        .then(({ results }) => {
          if (!stale) setAnswer({ failed: false, query, results });
        })
        .catch(() => {
          if (!stale) setAnswer({ failed: true, query, results: [] });
        });
    }, 150);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [query]);

  return {
    failed: answer?.failed === true && answer.query === query,
    query,
    results: query ? (answer?.results ?? null) : null,
    searching: query !== "" && answer?.query !== query,
  };
}

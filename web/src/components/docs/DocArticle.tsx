import { useEffect, useMemo, useState, type MouseEvent } from "react";

import { api } from "@/lib/api";
import { cn } from "@/lib/utils";

interface DocArticleProps {
  className?: string;
  html: string;
  /** The element, once it is on screen and again as null when it goes. */
  onElement?: (element: HTMLElement | null) => void;
  /** A link to another docs page was followed. */
  onOpenDoc: (id: string, anchor: string) => void;
  /** A link to a section of this page was followed. */
  onSection: (anchor: string) => void;
}

/**
 * One rendered docs page. The HTML comes from the server, made from this
 * install's own docs with raw HTML switched off (janus_cli/dashboard_docs.py),
 * so it is safe to place in the document.
 */
export function DocArticle({ className, html, onElement, onOpenDoc, onSection }: DocArticleProps) {
  // Held in state so the effect below runs when the element appears.
  const [article, setArticle] = useState<HTMLElement | null>(null);
  // One object per page text. React writes `innerHTML` again whenever it
  // is handed a new object here, even with the same text in it, and that
  // would throw away the pictures filled in below and the reader's place
  // on every unrelated re-render.
  const markup = useMemo(() => ({ __html: html }), [html]);

  useEffect(() => {
    onElement?.(article);
  }, [article, onElement]);

  // Images: `/api/` needs the session, which an <img> cannot send, so each
  // one is fetched here and shown from memory.
  useEffect(() => {
    if (!article) return;
    let stale = false;
    const urls: string[] = [];
    article.querySelectorAll<HTMLImageElement>("img[data-doc-asset]").forEach((img) => {
      const path = img.dataset.docAsset;
      if (!path) return;
      api
        .getDocsAsset(path)
        .then((blob) => {
          if (stale) return;
          const url = URL.createObjectURL(blob);
          urls.push(url);
          img.src = url;
        })
        .catch(() => {
          // The alt text stays in place of the picture.
        });
    });
    return () => {
      stale = true;
      urls.forEach((url) => URL.revokeObjectURL(url));
    };
  }, [article, html]);

  // Links inside the page: another page and a section are the reader's to
  // handle, anything else is an ordinary link that opens in a new tab.
  const onClick = (event: MouseEvent<HTMLElement>) => {
    if (event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = (event.target as HTMLElement).closest("a");
    if (!link) return;
    const docId = link.getAttribute("data-doc-id");
    if (docId) {
      event.preventDefault();
      onOpenDoc(docId, link.getAttribute("data-doc-anchor") ?? "");
      return;
    }
    const href = link.getAttribute("href") ?? "";
    if (href.startsWith("#")) {
      event.preventDefault();
      onSection(decodeURIComponent(href.slice(1)));
    }
  };

  return (
    <article
      ref={setArticle}
      className={cn("docs-prose", className)}
      onClick={onClick}
      dangerouslySetInnerHTML={markup}
    />
  );
}

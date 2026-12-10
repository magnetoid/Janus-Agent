import { Component, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/ui/empty-state";

interface PageErrorBoundaryProps {
  children: ReactNode;
  /** Changing this (the route) clears the error, so other pages still open. */
  resetKey: string;
}

/**
 * Keeps the sidebar and the other pages usable when one page fails.
 *
 * Pages load on demand, so a page can be missing: the dashboard was updated
 * while this tab was open, or the server is down. A failed import stays
 * failed, hence a full reload rather than another render.
 */
export class PageErrorBoundary extends Component<PageErrorBoundaryProps, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidUpdate(previous: PageErrorBoundaryProps) {
    if (this.state.failed && previous.resetKey !== this.props.resetKey) {
      this.setState({ failed: false });
    }
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <EmptyState
        action={<Button onClick={() => window.location.reload()}>Reload</Button>}
        description="The dashboard may have been updated since this tab was opened, or its server has stopped."
        role="alert"
        title="This page could not be loaded"
      />
    );
  }
}

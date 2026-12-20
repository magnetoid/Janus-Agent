// Labels and badge tones for cron run outcomes. Same labels as
// cron/outcomes.py::outcome_label so the CLI and dashboard agree.

const OUTCOME_EMOJI: Record<string, string> = {
  completed: "🟢",
  partial: "🟡",
  retrying: "🔵",
  blocked: "🟠",
  failed: "🔴",
  skipped: "⚪️",
};

export type CronOutcomeTone = "success" | "warning" | "destructive" | "secondary";

export function cronOutcomeLabel(outcome?: string | null): string {
  if (outcome === "unverified") return "unverified";
  const emoji = outcome ? OUTCOME_EMOJI[outcome] : undefined;
  return emoji ? `${emoji} ${outcome!.toUpperCase()}` : "";
}

export function cronOutcomeTone(outcome?: string | null): CronOutcomeTone {
  switch (outcome) {
    case "completed":
      return "success";
    case "partial":
    case "retrying":
    case "blocked":
      return "warning";
    case "failed":
      return "destructive";
    default:
      return "secondary";
  }
}

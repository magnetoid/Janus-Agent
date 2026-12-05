import markUrl from "@/assets/janus-mark.png";
import { cn } from "@/lib/utils";

/**
 * The Janus mark: the two-faced head, one face looking back (what the agent
 * has done and remembers), the other ahead (what it is about to do). Cut out
 * of its ground so it sits on the light and the dark theme alike.
 */
export function BrandMark({ className }: { className?: string }) {
  return (
    <img
      alt=""
      aria-hidden
      className={cn("size-6 shrink-0 object-contain", className)}
      src={markUrl}
    />
  );
}

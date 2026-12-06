import { cn } from '@/lib/utils'

// The blinking accent block after the boot screens' status line ("Connecting",
// "Anthropic connected"). The blink lives in styles.css (.blink-cursor), which
// holds it still when the OS asks for reduced motion.
export function BlinkCursor({ className }: { className?: string }) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'dither blink-cursor inline-block size-2 shrink-0 -translate-y-px rounded-[1px] text-primary',
        className
      )}
      data-slot="blink-cursor"
    />
  )
}

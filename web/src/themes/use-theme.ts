import { createContext, useContext } from "react";
import { FONT_CHOICES, THEME_DEFAULT_FONT_ID, type FontChoice } from "./fonts";
import { BUILTIN_THEMES, defaultTheme } from "./presets";
import type { DashboardTheme, ThemeListEntry, ThemeMode, ThemeScheme } from "./types";

// The context and its hook live apart from ThemeProvider so context.tsx
// exports only a component and React Fast Refresh keeps working.

/** Dark until the person says otherwise: the dashboard has always opened
 *  dark, and an update should not repaint it without being asked. */
export const DEFAULT_MODE: ThemeMode = "dark";

export interface ThemeContextValue {
  availableThemes: ThemeListEntry[];
  setTheme: (name: string) => void;
  /** The active theme in the look being painted: a single-look theme, so
   *  `theme.palette` and `theme.colorOverrides` are what is on screen. */
  theme: DashboardTheme;
  themeName: string;
  /** The appearance choice: `light`, `dark`, or `system`. */
  mode: ThemeMode;
  setMode: (mode: ThemeMode) => void;
  /** The look being painted. Differs from the choice in `system` mode,
   *  and whenever the active theme only has the other look. */
  scheme: ThemeScheme;
  /** The looks the active theme has. One entry means the appearance
   *  control has nothing to switch. */
  schemes: ThemeScheme[];
  /** Active font-override id (`THEME_DEFAULT_FONT_ID` = no override). */
  fontId: string;
  /** Curated font catalog for the picker. */
  fontChoices: FontChoice[];
  /** Set the font override (independent of theme). */
  setFont: (id: string) => void;
}

export const ThemeContext = createContext<ThemeContextValue>({
  theme: defaultTheme,
  themeName: "default",
  availableThemes: Object.values(BUILTIN_THEMES).map((t) => ({
    name: t.name,
    label: t.label,
    description: t.description,
  })),
  setTheme: () => {},
  mode: DEFAULT_MODE,
  setMode: () => {},
  scheme: "dark",
  schemes: ["dark", "light"],
  fontId: THEME_DEFAULT_FONT_ID,
  fontChoices: FONT_CHOICES,
  setFont: () => {},
});

export function useTheme(): ThemeContextValue {
  return useContext(ThemeContext);
}

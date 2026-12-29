// The look a person chose, kept in their browser: the light theme unless they switched to the dark one.
// index.html applies the choice before the first paint. Here it is read back, changed and remembered.
import { useState } from "react";

export type Theme = "light" | "dark";
export const THEME_KEY = "theme";

export const currentTheme = (): Theme => document.documentElement.dataset.theme === "dark" ? "dark" : "light";

export function applyTheme(theme: Theme) {
  if (theme === "dark") document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
  try {
    if (theme === "dark") localStorage.setItem(THEME_KEY, "dark");
    else localStorage.removeItem(THEME_KEY);
  } catch { /* Kept for this visit only. */ }
}

/** The theme on the page and a way to switch to the other one. */
export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    applyTheme(next);
    setTheme(next);
  };
  return [theme, toggle];
}

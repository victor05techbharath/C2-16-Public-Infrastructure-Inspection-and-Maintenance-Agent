/** Client-side theme management: Light default with Dark & System modes. */

export const THEME_STORAGE_KEY = "wardsense_theme";
export const VALID_THEMES = ["light", "dark", "system"];
export const DEFAULT_THEME = "light";

export function normalizeThemePreference(raw) {
  const val = String(raw || "").trim().toLowerCase();
  return VALID_THEMES.includes(val) ? val : DEFAULT_THEME;
}

export function getThemePreference() {
  try {
    if (typeof window === "undefined" || !window.localStorage) return DEFAULT_THEME;
    return normalizeThemePreference(window.localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return DEFAULT_THEME;
  }
}

export function getSystemPrefersDark() {
  try {
    return Boolean(typeof window !== "undefined" && window.matchMedia?.("(prefers-color-scheme: dark)")?.matches);
  } catch {
    return false;
  }
}

export function resolveEffectiveTheme(preference) {
  const pref = normalizeThemePreference(preference);
  if (pref === "system") {
    return getSystemPrefersDark() ? "dark" : "light";
  }
  return pref;
}

export function applyTheme(preference) {
  const pref = normalizeThemePreference(preference);
  const effective = resolveEffectiveTheme(pref);
  if (typeof document !== "undefined" && document.documentElement) {
    document.documentElement.dataset.theme = effective;
    document.documentElement.dataset.themePreference = pref;
  }
  return effective;
}

export function setThemePreference(preference) {
  const pref = normalizeThemePreference(preference);
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(THEME_STORAGE_KEY, pref);
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
  const effective = applyTheme(pref);
  if (typeof window !== "undefined") {
    window.dispatchEvent(new CustomEvent("ward-theme-change", { detail: { preference: pref, effective } }));
  }
  return { preference: pref, effective };
}

export function initTheme() {
  const pref = getThemePreference();
  const effective = applyTheme(pref);
  if (typeof window !== "undefined" && window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const listener = () => {
      if (getThemePreference() === "system") {
        const next = applyTheme("system");
        window.dispatchEvent(new CustomEvent("ward-theme-change", { detail: { preference: "system", effective: next } }));
      }
    };
    mq.addEventListener?.("change", listener);
    return () => mq.removeEventListener?.("change", listener);
  }
  return () => {};
}

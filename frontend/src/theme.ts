import { type CSSVariablesResolver, createTheme } from "@mantine/core";

/**
 * Status colors (F-UI-REFRESH UI-REFRESH-1), modelled on beets' `ui.colors`:
 * green for a strong match or an unchanged value, yellow for a medium match or a
 * warning, red for a weak match, an error or a value that changes.
 */
export const STATUS_TOKENS = [
  "success",
  "warning",
  "danger",
  "changed",
  "diffRemoved",
  "diffAdded",
] as const;
export type StatusToken = (typeof STATUS_TOKENS)[number];

/** Token values per scheme. Each reaches WCAG AA on the card background (UI-REFRESH-2). */
export const TOKEN_VALUES: Record<"light" | "dark", Record<StatusToken, string>> = {
  light: {
    success: "#1e7a34",
    warning: "#8a5800",
    danger: "#c42727",
    changed: "#c42727",
    diffRemoved: "#c42727",
    diffAdded: "#1e7a34",
  },
  dark: {
    success: "#69db7c",
    warning: "#ffd43b",
    danger: "#ff8787",
    changed: "#ff8787",
    diffRemoved: "#ff8787",
    diffAdded: "#69db7c",
  },
};

/** Backgrounds the tokens are checked against: body and card/paper per scheme. */
export const TOKEN_BACKGROUNDS: Record<"light" | "dark", string[]> = {
  light: ["#ffffff", "#f8f9fa"],
  dark: ["#242424", "#2e2e2e"],
};

function varName(token: StatusToken): string {
  return `--rifferr-color-${token.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`;
}

/** CSS value for a token, for `c={tc("changed")}` or `style={{ color: tc(…) }}`. */
export function tc(token: StatusToken): string {
  return `var(${varName(token)})`;
}

function schemeVars(scheme: "light" | "dark"): Record<string, string> {
  return Object.fromEntries(STATUS_TOKENS.map((t) => [varName(t), TOKEN_VALUES[scheme][t]]));
}

/**
 * YAML editor colors: each color of CodeMirror's `defaultHighlightStyle` (light-only) gets
 * a light and a dark value, so code reads in both schemes (AA on both backgrounds).
 */
export const CODE_COLORS: Record<string, { light: string; dark: string }> = {
  "#404740": { light: "#404740", dark: "#b4bcb4" }, // meta
  "#708": { light: "#770088", dark: "#d0a0ff" }, // keyword
  "#219": { light: "#221199", dark: "#9bb8ff" }, // atom, bool, null
  "#164": { light: "#116644", dark: "#7ee0b0" }, // number
  "#a11": { light: "#aa1111", dark: "#ffa8a8" }, // string
  "#e40": { light: "#b03000", dark: "#ffa94d" }, // regexp, escape
  "#00f": { light: "#0000ff", dark: "#8ab4ff" }, // variable definition
  "#30a": { light: "#3300aa", dark: "#b9a3ff" }, // local variable
  "#085": { light: "#007a4d", dark: "#63e6be" }, // type, namespace
  "#167": { light: "#116677", dark: "#66d9e8" }, // class name
  "#256": { light: "#225566", dark: "#9cc9e3" }, // special variable, macro
  "#00c": { light: "#0000cc", dark: "#8cc8ff" }, // property definition (YAML keys)
  "#940": { light: "#8a4500", dark: "#b0b0b0" }, // comment
  "#f00": { light: "#c42727", dark: "#ff8787" }, // invalid
};

/** CSS value for one of `defaultHighlightStyle`'s colors. */
export function codeColor(original: string): string {
  return `var(--rifferr-code-${original.slice(1)})`;
}

function codeVars(scheme: "light" | "dark"): Record<string, string> {
  return Object.fromEntries(
    Object.entries(CODE_COLORS).map(([k, v]) => [`--rifferr-code-${k.slice(1)}`, v[scheme]]),
  );
}

export const cssVariablesResolver: CSSVariablesResolver = () => ({
  variables: {},
  light: { ...schemeVars("light"), ...codeVars("light") },
  dark: { ...schemeVars("dark"), ...codeVars("dark") },
});

export const theme = createTheme({});

function channel(c: number): number {
  const s = c / 255;
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
}

function luminance(hex: string): number {
  const n = Number.parseInt(hex.slice(1), 16);
  const r = (n >> 16) & 255;
  const g = (n >> 8) & 255;
  const b = n & 255;
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);
}

/** WCAG contrast ratio of two `#rrggbb` colors. */
export function contrast(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x) as [number, number];
  return (hi + 0.05) / (lo + 0.05);
}

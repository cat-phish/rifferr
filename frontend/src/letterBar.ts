// Artist-initial letter bar for Library › Browse (LIBRARY-HUB-13): builds one beets regular
// expression query term on `albumartist`.

export const LETTERS = Array.from({ length: 26 }, (_, i) => String.fromCharCode(65 + i));
export const OTHER = "#";

export type LetterSelection = { from: string; to: string };

// Latin letters with no Unicode decomposition, folded by hand (a Unicode fact, not a setting).
const FOLDS: Record<string, string> = {
  a: "æ",
  d: "đð",
  h: "ħ",
  i: "ı",
  k: "ĸ",
  l: "ł",
  n: "ŋ",
  o: "øœ",
  s: "ß",
  t: "þŧ",
};

function buildClasses(): Record<string, string> {
  const out: Record<string, string> = {};
  for (const l of LETTERS) {
    const lower = l.toLowerCase();
    out[l] = lower + (FOLDS[lower] ?? "");
  }
  // Latin-1 Supplement through Latin Extended-B: letters whose NFD form starts with A–Z.
  for (let c = 0xc0; c < 0x250; c++) {
    const ch = String.fromCharCode(c);
    // İ lowercases to two code points; keep such letters as they are ((?i) covers case).
    const lower = ch.toLowerCase().length === 1 ? ch.toLowerCase() : ch;
    if (ch.toLowerCase() === ch.toUpperCase()) continue; // not a cased letter
    const base = lower.normalize("NFD")[0]?.toUpperCase();
    if (base !== undefined && base in out && lower !== base.toLowerCase()) {
      const cls = out[base] ?? "";
      if (!cls.includes(lower)) out[base] = cls + lower;
    }
  }
  return out;
}

const CLASSES = buildClasses();

/** The letters a selection covers, in A–Z order (`#` alone for the other bucket). */
export function covered(sel: LetterSelection): string[] {
  if (sel.from === OTHER || sel.to === OTHER) return [OTHER];
  const [a, b] = [sel.from, sel.to].sort();
  return LETTERS.filter((l) => l >= (a ?? "") && l <= (b ?? ""));
}

function escapeRegex(word: string): string {
  return word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** The beets query term for a selection, or "" for none. */
export function letterTerm(sel: LetterSelection | null, skipWords: readonly string[]): string {
  if (sel === null) return "";
  const letters = covered(sel);
  const cls =
    letters[0] === OTHER
      ? `^${LETTERS.map((l) => CLASSES[l] ?? "").join("")}`
      : letters.map((l) => CLASSES[l] ?? "").join("");
  const words = skipWords.map((w) => w.trim()).filter((w) => w.length > 0);
  const prefix =
    words.length === 0
      ? ""
      : (() => {
          const alt = `(?:${words.map(escapeRegex).join("|")})`;
          return `(?:${alt} |(?!${alt} ))`;
        })();
  // Single-quoted: beets splits a query with shlex, and the skip-word part has spaces.
  return shellQuote(`albumartist::(?i)^${prefix}[${cls}]`);
}

function shellQuote(text: string): string {
  return `'${text.replace(/'/g, `'"'"'`)}'`;
}

/** The typed query AND the letter term. */
export function withLetters(query: string, term: string): string {
  return [query.trim(), term].filter((s) => s.length > 0).join(" ");
}

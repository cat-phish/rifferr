import { describe, expect, it } from "vitest";
import { LETTERS, covered, letterTerm, withLetters } from "./letterBar";

// Python `re` and JS RegExp agree on this subset; `(?i)` becomes the `i` flag here.
function matcher(term: string): RegExp {
  const inner = term.slice(1, -1).replace(/'"'"'/g, "'");
  const pattern = inner.replace(/^albumartist::\(\?i\)/, "");
  return new RegExp(pattern, "iu");
}

function bucket(name: string, skip: string[] = ["The"]): string[] {
  const letters = LETTERS.filter((l) => matcher(letterTerm({ from: l, to: l }, skip)).test(name));
  if (matcher(letterTerm({ from: "#", to: "#" }, skip)).test(name)) letters.push("#");
  return letters;
}

describe("LIBRARY_HUB_13 letter bar", () => {
  it("LIBRARY_HUB_13 files each name under exactly one letter", () => {
    expect(bucket("The Beatles")).toEqual(["B"]);
    expect(bucket("Theatre of Tragedy")).toEqual(["T"]);
    expect(bucket("The The")).toEqual(["T"]);
    expect(bucket("Ólafur Arnalds")).toEqual(["O"]);
    expect(bucket("Øystein")).toEqual(["O"]);
    expect(bucket("Œuvre")).toEqual(["O"]);
    expect(bucket("Ærosmith")).toEqual(["A"]);
    expect(bucket("Łona")).toEqual(["L"]);
    expect(bucket("Þursaflokkurinn")).toEqual(["T"]);
    expect(bucket("Émilie Simon")).toEqual(["E"]);
    expect(bucket("bad manners")).toEqual(["B"]);
    expect(bucket("10cc")).toEqual(["#"]);
    expect(bucket("+44")).toEqual(["#"]);
  });

  it("LIBRARY_HUB_13 skip words come from the profile", () => {
    expect(bucket("Die Ärzte", ["The", "Die"])).toEqual(["A"]);
    expect(bucket("Die Ärzte")).toEqual(["D"]);
    expect(bucket("The Beatles", [])).toEqual(["T"]);
    expect(letterTerm({ from: "B", to: "B" }, [])).not.toContain("?:");
  });

  it("LIBRARY_HUB_13 a range in either order", () => {
    expect(covered({ from: "F", to: "A" })).toEqual(["A", "B", "C", "D", "E", "F"]);
    expect(letterTerm({ from: "F", to: "A" }, ["The"])).toBe(
      letterTerm({ from: "A", to: "F" }, ["The"]),
    );
    expect(bucket("Gamma")).toEqual(["G"]);
    const af = matcher(letterTerm({ from: "A", to: "F" }, ["The"]));
    expect(af.test("Faith No More")).toBe(true);
    expect(af.test("Gamma")).toBe(false);
  });

  it("LIBRARY_HUB_13 the term is quoted for beets' shlex split and ANDed", () => {
    const term = letterTerm({ from: "B", to: "B" }, ["The"]);
    expect(term.startsWith("'albumartist::(?i)^")).toBe(true);
    expect(term.endsWith("'")).toBe(true);
    expect(letterTerm({ from: "B", to: "B" }, ["L'"])).toContain(`L'"'"'`);
    expect(withLetters(" genre:metal ", term)).toBe(`genre:metal ${term}`);
    expect(withLetters("", term)).toBe(term);
    expect(withLetters("genre:metal", "")).toBe("genre:metal");
    expect(letterTerm(null, ["The"])).toBe("");
  });
});

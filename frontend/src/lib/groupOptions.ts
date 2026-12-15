import type { ChoiceReview, VariantChoice } from "../api/types";

/** One option of a group card: the union by label of the ticked albums' options
 * (CHOICE-GROUPS-5). */
export type GroupOption = {
  label: string;
  offered: number;
  suggested: number;
  bestRank: number;
  order: number;
  /** Albums it would change nothing for (CHOICE-MEMORY-1, -6a). */
  current: number;
  /** No actions (CHOICE-SCOPE-1); changes an album field for some album (CHOICE-SCOPE-7). */
  noChange: boolean;
  albumScope: boolean;
  /** The most it was remembered for any of the albums (CHOICE-MEMORY-5, -6a). */
  remembered: number;
  /** Variant metadata when this is an artist-variant option (ARTIST-VARIANTS-12g). */
  variant: VariantChoice | null;
  /** True if any ticked album has move_problems blocking this option (ARTIST-VARIANTS-12b). */
  blocked: boolean;
};

export function groupOptions(reviews: readonly ChoiceReview[]): {
  options: GroupOption[];
  suggested: string | null;
} {
  const byLabel = new Map<string, GroupOption>();
  for (const r of reviews) {
    const offers = r.options.filter((o) => !o.from_ai);
    offers.forEach((o, rank) => {
      const g = byLabel.get(o.label) ?? {
        label: o.label,
        offered: 0,
        suggested: 0,
        bestRank: rank,
        order: byLabel.size,
        current: 0,
        noChange: o.no_change,
        albumScope: false,
        remembered: 0,
        variant: null,
        blocked: false,
      };
      g.offered += 1;
      if (o.current) g.current += 1;
      if (o.album_scope) g.albumScope = true;
      g.remembered = Math.max(g.remembered, o.remembered);
      g.bestRank = Math.min(g.bestRank, rank);
      if (o.key === r.suggested) g.suggested += 1;
      if (o.variant != null) {
        if (g.variant == null) {
          g.variant = o.variant;
        } else {
          const existing = g.variant.move_problems ?? [];
          const extra = (o.variant.move_problems ?? []).filter((p) => !existing.includes(p));
          if (extra.length > 0) {
            g.variant = { ...g.variant, move_problems: [...existing, ...extra] };
          }
        }
        if ((o.variant.move_problems ?? []).length > 0) g.blocked = true;
      }
      byLabel.set(o.label, g);
    });
  }
  const options = [...byLabel.values()].sort(
    (a, b) => b.offered - a.offered || a.bestRank - b.bestRank || a.order - b.order,
  );
  let suggested: GroupOption | null = null;
  for (const o of options) if (o.suggested > (suggested?.suggested ?? 0)) suggested = o;
  return { options, suggested: suggested?.label ?? null };
}

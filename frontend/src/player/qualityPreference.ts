import type { Preferences } from "../preferenceModel";

export function preferredVariant<T extends { width: number; height: number }>(
  variants: readonly T[], quality: Preferences["quality"],
): T | undefined {
  if (quality === "auto" || !variants.length) return undefined;
  return variants.reduce((selected, variant) => {
    const difference = variant.width * variant.height - selected.width * selected.height;
    return (quality === "best" ? difference > 0 : difference < 0) ? variant : selected;
  });
}

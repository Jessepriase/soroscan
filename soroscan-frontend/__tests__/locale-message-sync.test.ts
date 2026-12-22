import en from "../messages/en.json";
import es from "../messages/es.json";

const locales = [
  { name: "en", messages: en },
  { name: "es", messages: es },
];

function flatten(value: unknown, prefix = ""): Record<string, string> {
  if (typeof value === "string") return { [prefix]: value };
  if (!value || typeof value !== "object" || Array.isArray(value)) return {};
  return Object.entries(value).reduce<Record<string, string>>((result, [key, child]) => ({
    ...result,
    ...flatten(child, prefix ? `${prefix}.${key}` : key),
  }), {});
}

describe("locale message files", () => {
  const flattened = locales.map(({ name, messages }) => ({ name, messages: flatten(messages) }));
  const reference = flattened[0]!;

  it("contains the same dotted message keys in every locale", () => {
    const referenceKeys = Object.keys(reference.messages).sort();
    for (const locale of flattened.slice(1)) {
      const keys = Object.keys(locale.messages);
      const missing = referenceKeys.filter((key) => !(key in locale.messages));
      const extra = keys.filter((key) => !(key in reference.messages));
      expect({ missing, extra }).toEqual({ missing: [], extra: [] });
    }
  });

  it.each(flattened.map(({ name, messages }) => [name, messages] as const))(
    "%s has no empty message values",
    (_name, messages) => {
      expect(Object.entries(messages).filter(([, value]) => value.trim() === "")).toEqual([]);
    },
  );

  it("preserves placeholders for every message in each locale", () => {
    const placeholders = (value: string) => (value.match(/\{[^{}]+\}/g) ?? []).sort();
    for (const locale of flattened.slice(1)) {
      for (const [key, value] of Object.entries(reference.messages)) {
        if (locale.messages[key] === undefined) continue;
        expect(placeholders(locale.messages[key]!)).toEqual(placeholders(value));
      }
    }
  });
});

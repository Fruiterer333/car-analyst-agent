const unitLabels: Record<string, string> = {
  count: "笔",
  USD: "美元",
  miles: "英里",
  years: "年",
  score: "分",
  other: "",
  ratio: "%",
};
export function displayUnit(unit?: string): string {
  return unit ? (unitLabels[unit] ?? unit) : "";
}

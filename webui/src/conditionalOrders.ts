export function conditionSymbol(comparator?: string) {
  return ({ price_lt: "<", price_lte: "≤", price_gt: ">", price_gte: "≥" } as Record<string, string>)[comparator ?? ""] ?? "关系未记录";
}

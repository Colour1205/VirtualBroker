// Convert valid decimal or exponent notation into scaled integers for exact capacity comparisons.
function decimalParts(value) {
  const match = /^(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(String(value).trim());
  if (!match || !(match[1] || match[2])) return null;
  const digits = (match[1] || "") + (match[2] || "");
  const scale = (match[2]?.length || 0) - Number(match[3] || 0);
  if (Math.abs(scale) > 80 || digits.length > 80) return null;
  return { numerator: BigInt(digits) * 10n ** BigInt(Math.max(0, -scale)), denominator: 10n ** BigInt(Math.max(0, scale)) };
}

export function maxBuyQuantity(cash, price) {
  const funds = decimalParts(cash), quote = decimalParts(price);
  if (!funds || !quote || !quote.numerator) return "0";
  const units = funds.numerator * quote.denominator * 100000000n / (funds.denominator * quote.numerator);
  if (units >= 100000000000000000n) return "1000000000";
  const fractional = String(units % 100000000n).padStart(8, "0").replace(/0+$/, "");
  return String(units / 100000000n) + (fractional ? "." + fractional : "");
}

export function fitsQuantity(value, maximum) {
  const units = decimalParts(value), cap = decimalParts(maximum);
  return Boolean(units && cap && units.numerator > 0n &&
    units.numerator * cap.denominator <= cap.numerator * units.denominator);
}

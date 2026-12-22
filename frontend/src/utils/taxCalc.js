/**
 * USN "Income" (УСН «Доходы») tax calculator for Russian individual entrepreneurs (ИП).
 *
 * Per Art. 346.21 and Art. 430 of the Tax Code (НК РФ):
 * - 1% insurance contribution applies to income above 300,000 RUB (annual threshold),
 *   capped by the statutory maximum (300,888 RUB in 2025, 321,818 RUB in 2026).
 * - An IP without employees may deduct up to 100% of the calculated USN tax;
 *   an IP with employees may deduct up to 50%.
 */

export const USN_OVER_300K_THRESHOLD = 300000;
export const USN_OVER_300K_CAP_2025 = 300888;
export const USN_OVER_300K_CAP_2026 = 321818;

export function calculateUsnIncomeTax({
  income = 0,
  rate = 0.06,
  fixedContributions = 0,
  hasEmployees = false,
  over300kCap = USN_OVER_300K_CAP_2026,
} = {}) {
  const safeIncome = Math.max(0, Number(income) || 0);
  const safeRate = Math.max(0, Number(rate) || 0);
  const safeFixed = Math.max(0, Number(fixedContributions) || 0);
  const usnCalculated = safeIncome * safeRate;
  const rawOver300k =
    safeIncome > USN_OVER_300K_THRESHOLD
      ? (safeIncome - USN_OVER_300K_THRESHOLD) * 0.01
      : 0;
  const over300k = Math.min(rawOver300k, Math.max(0, Number(over300kCap) || 0));
  const totalContributions = safeFixed + over300k;
  const maxDeduction = usnCalculated * (hasEmployees ? 0.5 : 1.0);
  const deductedContributions = Math.min(totalContributions, maxDeduction);
  const usnPayable = Math.max(0, usnCalculated - deductedContributions);
  const totalPayable = usnPayable + totalContributions;

  return {
    income: safeIncome,
    usnCalculated,
    over300k,
    fixedContributions: safeFixed,
    totalContributions,
    deductedContributions,
    usnPayable,
    totalPayable,
  };
}

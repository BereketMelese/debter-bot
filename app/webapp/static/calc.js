/**
 * Pure integer-santim calculator for shop counter multi-item sums (e.g. "30 + 140.50 + 55").
 * Zero floats, zero eval().
 */
export function evaluateEtbSum(rawInput) {
  const raw = String(rawInput || "").trim();
  if (!raw) {
    return { ok: false, errorKey: "err_amount_invalid" };
  }
  if (raw.startsWith("-")) {
    return { ok: false, errorKey: "err_amount_non_positive" };
  }

  const terms = raw.split("+").map((part) => part.replace(/[,\s_]/g, ""));
  if (terms.some((part) => !part)) {
    return { ok: false, errorKey: "err_amount_invalid" };
  }

  let totalSantim = 0;
  for (const term of terms) {
    if (term.startsWith("-")) {
      return { ok: false, errorKey: "err_amount_non_positive" };
    }
    if (!/^(?:\d+(?:\.\d*)?|\.\d+)$/.test(term)) {
      return { ok: false, errorKey: "err_amount_invalid" };
    }
    const [wholePart = "0", fracPart = ""] = term.split(".");
    if (fracPart.length > 2) {
      return { ok: false, errorKey: "err_amount_too_many_decimals" };
    }
    const whole = Number.parseInt(wholePart || "0", 10);
    const frac = Number.parseInt((fracPart + "00").slice(0, 2), 10);
    const termSantim = whole * 100 + frac;
    if (termSantim <= 0) {
      return { ok: false, errorKey: "err_amount_non_positive" };
    }
    totalSantim += termSantim;
    if (totalSantim > 1_000_000_000) {
      return { ok: false, errorKey: "err_amount_too_large" };
    }
  }

  const wholeEtb = Math.floor(totalSantim / 100);
  const remSantim = totalSantim % 100;
  const plainAmount =
    remSantim === 0
      ? String(wholeEtb)
      : `${wholeEtb}.${String(remSantim).padStart(2, "0")}`;
  const formattedEtb =
    remSantim === 0
      ? wholeEtb.toLocaleString("en-US")
      : `${wholeEtb.toLocaleString("en-US")}.${String(remSantim).padStart(2, "0")}`;

  return {
    ok: true,
    santim: totalSantim,
    plainAmount,
    formattedEtb,
    isMultiTerm: terms.length > 1,
  };
}

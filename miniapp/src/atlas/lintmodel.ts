// The pure part of the hygiene screen: what differs between two conflicting claims.

/** Words of two claims compared: the words only A has, only B has, and those both share, in order.
 *  A longest-common-subsequence over words, which is all two sentences need. */
export function wordDiff(a: string, b: string): { text: string; side: "same" | "a" | "b" }[] {
  const x = a.split(/(\s+)/).filter(Boolean);
  const y = b.split(/(\s+)/).filter(Boolean);
  const n = x.length;
  const m = y.length;
  const table = Array.from({ length: n + 1 }, () => new Int32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) table[i][j] = x[i] === y[j] ? table[i + 1][j + 1] + 1 : Math.max(table[i + 1][j], table[i][j + 1]);
  const out: { text: string; side: "same" | "a" | "b" }[] = [];
  const push = (text: string, side: "same" | "a" | "b") => {
    const last = out[out.length - 1];
    if (last && last.side === side) last.text += text;
    else out.push({ text, side });
  };
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (x[i] === y[j]) {
      push(x[i], "same");
      i++;
      j++;
    } else if (table[i + 1][j] >= table[i][j + 1]) push(x[i++], "a");
    else push(y[j++], "b");
  }
  while (i < n) push(x[i++], "a");
  while (j < m) push(y[j++], "b");
  return out;
}

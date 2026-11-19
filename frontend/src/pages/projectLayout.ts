export function projectRowSizes(count: number): number[] {
  if (count === 0) return [];
  if (count <= 3) return [count];

  const triples = Math.floor(count / 3);
  const remainder = count % 3;
  const rows = Array<number>(triples).fill(3);
  if (remainder === 1) rows.splice(-1, 1, 2, 2);
  if (remainder === 2) rows.push(2);
  return rows;
}

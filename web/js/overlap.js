// overlap.js: pure side-by-side layout for overlapping time ranges (calendar day columns).
// Input items need numeric `top` and `bottom` (any unit, e.g. minutes). Output adds
// `col` (0-based), `cols` (columns in its overlap cluster) and `cluster` (0-based index of the cluster, in time
// order) without mutating the input. Items that only touch (one ends where the next starts) are not overlapping.

export function layoutOverlaps(items) {
  const sorted = items
    .map((it, i) => ({ ...it, _i: i }))
    .sort((a, b) => a.top - b.top || b.bottom - a.bottom || a._i - b._i);
  const out = [];
  let cluster = [];
  let clusterEnd = -Infinity;
  const colEnds = [];
  let clusterNo = 0;

  const flush = () => {
    const cols = Math.max(1, ...cluster.map((c) => c.col + 1));
    for (const c of cluster) out.push({ ...c, cols, cluster: clusterNo });
    clusterNo += 1;
    cluster = [];
    colEnds.length = 0;
  };

  for (const it of sorted) {
    if (cluster.length && it.top >= clusterEnd) {
      flush();
      clusterEnd = -Infinity;
    }
    let col = colEnds.findIndex((end) => end <= it.top);
    if (col === -1) {
      col = colEnds.length;
      colEnds.push(it.bottom);
    } else {
      colEnds[col] = it.bottom;
    }
    cluster.push({ ...it, col });
    clusterEnd = Math.max(clusterEnd, it.bottom);
  }
  if (cluster.length) flush();
  return out.sort((a, b) => a._i - b._i).map(({ _i, ...rest }) => rest);
}

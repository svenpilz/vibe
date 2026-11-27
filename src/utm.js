const A = 6378137.0;
const F = 1 / 298.257223563;
const E2 = F * (2 - F);
const EP2 = E2 / (1 - E2);
const K0 = 0.9996;

export function wgs84ToUtm33(lat, lon) {
  const latr = (lat * Math.PI) / 180;
  const lonr = (lon * Math.PI) / 180;
  const lon0 = ((33 - 1) * 6 - 180 + 3) * (Math.PI / 180);
  const N = A / Math.sqrt(1 - E2 * Math.sin(latr) ** 2);
  const T = Math.tan(latr) ** 2;
  const C = EP2 * Math.cos(latr) ** 2;
  const Aa = Math.cos(latr) * (lonr - lon0);
  const M = A * (
    (1 - E2 / 4 - (3 * E2 ** 2) / 64 - (5 * E2 ** 3) / 256) * latr
    - (3 * E2 / 8 + (3 * E2 ** 2) / 32 + (45 * E2 ** 3) / 1024) * Math.sin(2 * latr)
    + (15 * E2 ** 2 / 256 + (45 * E2 ** 3) / 1024) * Math.sin(4 * latr)
    - (35 * E2 ** 3 / 3072) * Math.sin(6 * latr)
  );
  const e = K0 * N * (Aa + (1 - T + C) * Aa ** 3 / 6 + (5 - 18 * T + T ** 2 + 72 * C - 58 * EP2) * Aa ** 5 / 120) + 500000;
  const n = K0 * (M + N * Math.tan(latr) * (Aa ** 2 / 2 + (5 - T + 9 * C + 4 * C ** 2 - 58 * EP2) * Aa ** 4 / 24 + (61 - 58 * T + T ** 2 + 600 * C - 330 * EP2) * Aa ** 6 / 720));
  return [e, n];
}

import math

WGS84_A = 6378137.0
WGS84_F = 1 / 298.257223563
E2 = WGS84_F * (2 - WGS84_F)
EP2 = E2 / (1 - E2)
K0 = 0.9996


def wgs84_to_utm33(lat, lon):
    latr, lonr = math.radians(lat), math.radians(lon)
    lon0 = math.radians((33 - 1) * 6 - 180 + 3)
    N = WGS84_A / math.sqrt(1 - E2 * math.sin(latr) ** 2)
    T = math.tan(latr) ** 2
    C = EP2 * math.cos(latr) ** 2
    A = math.cos(latr) * (lonr - lon0)
    M = WGS84_A * (
        (1 - E2 / 4 - 3 * E2 ** 2 / 64 - 5 * E2 ** 3 / 256) * latr
        - (3 * E2 / 8 + 3 * E2 ** 2 / 32 + 45 * E2 ** 3 / 1024) * math.sin(2 * latr)
        + (15 * E2 ** 2 / 256 + 45 * E2 ** 3 / 1024) * math.sin(4 * latr)
        - (35 * E2 ** 3 / 3072) * math.sin(6 * latr)
    )
    e = K0 * N * (A + (1 - T + C) * A ** 3 / 6 + (5 - 18 * T + T ** 2 + 72 * C - 58 * EP2) * A ** 5 / 120) + 500000
    n = K0 * (M + N * math.tan(latr) * (A ** 2 / 2 + (5 - T + 9 * C + 4 * C ** 2 - 58 * EP2) * A ** 4 / 24 + (61 - 58 * T + T ** 2 + 600 * C - 330 * EP2) * A ** 6 / 720))
    return e, n


def utm33_to_wgs84(e, n):
    e = e - 500000
    lon0 = math.radians((33 - 1) * 6 - 180 + 3)
    M = n / K0
    mu = M / (WGS84_A * (1 - E2 / 4 - 3 * E2 ** 2 / 64 - 5 * E2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - E2)) / (1 + math.sqrt(1 - E2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu)
            + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
            + (151 * e1 ** 3 / 96) * math.sin(6 * mu)
            + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    N1 = WGS84_A / math.sqrt(1 - E2 * math.sin(phi1) ** 2)
    T1 = math.tan(phi1) ** 2
    C1 = EP2 * math.cos(phi1) ** 2
    R1 = WGS84_A * (1 - E2) / (1 - E2 * math.sin(phi1) ** 2) ** 1.5
    D = e / (N1 * K0)
    lat = phi1 - (N1 * math.tan(phi1) / R1) * (D ** 2 / 2 - (5 + 3 * T1 + 10 * C1 - 4 * C1 ** 2 - 9 * EP2) * D ** 4 / 24 + (61 + 90 * T1 + 298 * C1 + 45 * T1 ** 2 - 252 * EP2 - 3 * C1 ** 2) * D ** 6 / 720)
    lon = lon0 + (D - (1 + 2 * T1 + C1) * D ** 3 / 6 + (5 - 2 * C1 + 28 * T1 - 3 * C1 ** 2 + 8 * EP2 + 24 * T1 ** 2) * D ** 5 / 120) / math.cos(phi1)
    return math.degrees(lat), math.degrees(lon)

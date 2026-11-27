import struct
import zlib

TS = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4, 16: 8, 17: 8, 18: 8}
FMT = {1: 'B', 3: 'H', 4: 'I', 6: 'b', 8: 'h', 9: 'i', 11: 'f', 12: 'd', 13: 'I', 16: 'Q', 17: 'q'}


def read_tags(data):
    end = '<' if data[:2] == b'II' else '>'
    magic, ifd_off = struct.unpack(end + 'HI', data[2:8])
    if magic != 42:
        raise ValueError('not a classic TIFF')
    n = struct.unpack(end + 'H', data[ifd_off:ifd_off + 2])[0]
    tags = {}
    for i in range(n):
        off = ifd_off + 2 + i * 12
        tag, typ, cnt, val = struct.unpack(end + 'HHII', data[off:off + 12])
        size = TS.get(typ, 1) * cnt
        raw = data[off + 8:off + 12][:size] if size <= 4 else data[val:val + size]
        raw = raw + b'\x00' * (size - len(raw))
        if typ == 2:
            vals = (raw.rstrip(b'\x00').decode('utf-8', 'replace'),)
        elif typ == 5:
            pairs = struct.unpack(end + f'{cnt * 2}I', raw)
            vals = tuple(a / b if b else 0.0 for a, b in zip(pairs[0::2], pairs[1::2]))
        elif typ in FMT:
            vals = struct.unpack(end + f'{cnt}{FMT[typ]}', raw)
        else:
            vals = (raw,)
        tags[tag] = vals if cnt != 1 else vals[0]
    return end, tags


def _lzw_decode(raw):
    out = bytearray()
    table = {i: bytes([i]) for i in range(256)}
    next_code, bits, prev = 258, 9, None
    bitpos = 0

    def read_code(bp, nbits):
        v = 0
        for k in range(nbits):
            byte = raw[(bp + k) // 8] if (bp + k) // 8 < len(raw) else 0
            v = (v << 1) | ((byte >> (7 - (bp + k) % 8)) & 1)
        return v

    while True:
        code = read_code(bitpos, bits)
        bitpos += bits
        if code == 256:
            table = {i: bytes([i]) for i in range(256)}
            next_code, bits, prev = 258, 9, None
            continue
        if code == 257:
            break
        if prev is None:
            entry = table[code]
            out += entry
            prev = entry
        else:
            entry = table.get(code, prev + prev[:1])
            out += entry
            table[next_code] = prev + entry[:1]
            next_code += 1
            prev = entry
        if next_code == (1 << bits) - 1 and bits < 12:
            bits += 1
    return bytes(out)


def _decompress(raw, comp):
    if comp == 1:
        return raw
    if comp in (8, 32946):
        return zlib.decompress(raw)
    if comp == 5:
        return _lzw_decode(raw)
    if comp == 32773:
        out = bytearray()
        i = 0
        while i < len(raw):
            n = raw[i]
            i += 1
            if n < 128:
                out += raw[i:i + n + 1]
                i += n + 1
            elif n > 128:
                out += raw[i:i + 1] * (257 - n)
                i += 1
        return bytes(out)
    raise ValueError(f'unsupported compression {comp}')


def read_raster(path):
    data = open(path, 'rb').read()
    end, tags = read_tags(data)
    w, h = int(tags[256]), int(tags[257])
    bps = tags.get(258, 8)
    comp = tags.get(259, 1)
    spp = tags.get(277, 1)
    sfmt = tags.get(339, 1)
    if 324 in tags:
        tw, tl = int(tags[322]), int(tags[323])
        offs = tags[324] if isinstance(tags[324], tuple) else (tags[324],)
        cnts = tags[325] if isinstance(tags[325], tuple) else (tags[325],)
        tiles_x = (w + tw - 1) // tw
        raw = bytearray()
        for ty in range((h + tl - 1) // tl):
            for tx in range(tiles_x):
                i = ty * tiles_x + tx
                raw += _decompress(data[offs[i]:offs[i] + cnts[i]], comp)
        raw = bytes(raw)
    else:
        offs = tags[273] if isinstance(tags[273], tuple) else (tags[273],)
        cnts = tags[279] if isinstance(tags[279], tuple) else (tags[279],)
        raw = b''.join(_decompress(data[o:o + c], comp) for o, c in zip(offs, cnts))
    count = w * h * spp
    if sfmt == 3 and bps == 32:
        vals = list(struct.unpack(end + f'{count}f', raw[:count * 4]))
    elif bps == 8 and sfmt == 1:
        vals = list(struct.unpack(end + f'{count}B', raw[:count]))
    elif bps == 16 and sfmt == 1:
        vals = list(struct.unpack(end + f'{count}H', raw[:count * 2]))
    elif sfmt == 3 and bps == 64:
        vals = list(struct.unpack(end + f'{count}d', raw[:count * 8]))
    else:
        raise ValueError(f'unsupported sample format {sfmt}/{bps}')
    return {'width': w, 'height': h, 'spp': spp, 'bps': bps, 'sample_format': sfmt,
            'values': vals, 'tags': tags, 'end': end}


def colormap(tags):
    cm = tags.get(320)
    if cm is None:
        return None
    n = len(cm) // 3
    return [(cm[i] >> 8, cm[n + i] >> 8, cm[2 * n + i] >> 8) for i in range(n)]

"""Pure-Python ISO/IEC 18004 QR code encoder (byte mode, ECC level M, versions 1-10)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.util.coded_error import CodedValueError

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf()


@dataclass(frozen=True, slots=True)
class _QrVersionSpec:
    version: int
    data_codewords: int
    ec_per_block: int
    blocks: tuple[tuple[int, int], ...]
    alignment: tuple[int, ...]

    @property
    def size(self) -> int:
        return 17 + 4 * self.version

    @property
    def count_bits(self) -> int:
        return 8 if self.version <= 9 else 16

    @property
    def max_bytes(self) -> int:
        # 4-bit mode + count_bits overhead, rounded up to whole bytes.
        overhead_bits = 4 + self.count_bits
        return (self.data_codewords * 8 - overhead_bits) // 8


# ISO/IEC 18004 Table 9 (ECC level M) and Annex E (alignment centers), versions 1-10.
_VERSION_SPECS: tuple[_QrVersionSpec, ...] = (
    _QrVersionSpec(1, 16, 10, ((1, 16),), ()),
    _QrVersionSpec(2, 28, 16, ((1, 28),), (6, 18)),
    _QrVersionSpec(3, 44, 26, ((1, 44),), (6, 22)),
    _QrVersionSpec(4, 64, 18, ((2, 32),), (6, 26)),
    _QrVersionSpec(5, 86, 24, ((2, 43),), (6, 30)),
    _QrVersionSpec(6, 108, 16, ((4, 27),), (6, 34)),
    _QrVersionSpec(7, 124, 18, ((4, 31),), (6, 22, 38)),
    _QrVersionSpec(8, 154, 22, ((2, 38), (2, 39)), (6, 24, 42)),
    _QrVersionSpec(9, 182, 22, ((3, 36), (2, 37)), (6, 26, 46)),
    _QrVersionSpec(10, 216, 26, ((4, 43), (1, 44)), (6, 28, 50)),
)


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        next_poly = [0] * (len(poly) + 1)
        for p_idx, p_val in enumerate(poly):
            next_poly[p_idx] ^= _gf_mul(p_val, factor[0])
            next_poly[p_idx + 1] ^= _gf_mul(p_val, factor[1])
        poly = next_poly
    return poly


def _rs_remainder(data: Sequence[int], ec_count: int) -> list[int]:
    gen = _rs_generator_poly(ec_count)
    buf = [*data, *([0] * ec_count)]
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


def _select_spec(payload: bytes) -> _QrVersionSpec:
    if not payload:
        raise CodedValueError("QR code payload must not be empty", code="qr_payload_empty")
    for spec in _VERSION_SPECS:
        if len(payload) <= spec.max_bytes:
            return spec
    raise CodedValueError(
        f"QR code payload exceeds maximum supported length ({_VERSION_SPECS[-1].max_bytes} bytes)",
        code="qr_payload_too_long",
    )


def _encode_data_codewords(payload: bytes, spec: _QrVersionSpec) -> list[int]:
    bits: list[int] = []

    def _push(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    _push(0b0100, 4)  # Byte mode indicator.
    _push(len(payload), spec.count_bits)
    for byte in payload:
        _push(byte, 8)

    capacity_bits = spec.data_codewords * 8
    terminator = min(4, capacity_bits - len(bits))
    bits.extend([0] * terminator)
    if len(bits) % 8:
        bits.extend([0] * (8 - (len(bits) % 8)))

    codewords = [
        sum(bits[i + bit] << (7 - bit) for bit in range(8)) for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < spec.data_codewords:
        codewords.append(pad_bytes[pad_idx])
        pad_idx ^= 1
    return codewords


def _interleave_codewords(data: list[int], spec: _QrVersionSpec) -> list[int]:
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, block_len in spec.blocks:
        for _ in range(count):
            chunk = data[offset : offset + block_len]
            offset += block_len
            data_blocks.append(chunk)
            ec_blocks.append(_rs_remainder(chunk, spec.ec_per_block))

    out: list[int] = []
    max_data = max(len(block) for block in data_blocks)
    for col in range(max_data):
        for block in data_blocks:
            if col < len(block):
                out.append(block[col])
    for col in range(spec.ec_per_block):
        for block in ec_blocks:
            out.append(block[col])
    return out


def _place_finder(grid: list[list[bool | None]], top: int, left: int) -> None:
    size = len(grid)
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = top + dr, left + dc
            if 0 <= r < size and 0 <= c < size:
                if dr in (-1, 7) or dc in (-1, 7):
                    grid[r][c] = False
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    grid[r][c] = True
                else:
                    grid[r][c] = False


def _place_alignment(grid: list[list[bool | None]], center_r: int, center_c: int) -> None:
    if grid[center_r][center_c] is not None:
        return
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dark = max(abs(dr), abs(dc)) in (0, 2)
            grid[center_r + dr][center_c + dc] = dark


def _format_info_bits(mask: int) -> int:
    # ECC level M = 0b00.
    data = (0b00 << 3) | (mask & 0b111)
    rem = data << 10
    for shift in range(14, 9, -1):
        if rem & (1 << shift):
            rem ^= 0x537 << (shift - 10)
    return ((data << 10) | rem) ^ 0x5412


def _version_info_bits(version: int) -> int:
    rem = version << 12
    for shift in range(17, 11, -1):
        if rem & (1 << shift):
            rem ^= 0x1F25 << (shift - 12)
    return (version << 12) | rem


def _build_base_grid(spec: _QrVersionSpec) -> tuple[list[list[bool | None]], list[list[bool]]]:
    size = spec.size
    grid: list[list[bool | None]] = [[None] * size for _ in range(size)]
    _place_finder(grid, 0, 0)
    _place_finder(grid, 0, size - 7)
    _place_finder(grid, size - 7, 0)

    # Place alignment patterns BEFORE timing patterns so row-6/col-6 alignment centers
    # on versions 7-10 are never skipped; finder overlaps are skipped because finders
    # are already populated.
    for r in spec.alignment:
        for c in spec.alignment:
            _place_alignment(grid, r, c)

    for i in range(8, size - 8):
        dark = i % 2 == 0
        if grid[6][i] is None:
            grid[6][i] = dark
        if grid[i][6] is None:
            grid[i][6] = dark

    # Reserve format info slots, then place the fixed dark module at (4*version + 9, 8).
    for i in range(9):
        if i != 6:
            grid[8][i] = False
            grid[i][8] = False
    for i in range(8):
        grid[8][size - 1 - i] = False
    for i in range(7):
        grid[size - 1 - i][8] = False
    grid[4 * spec.version + 9][8] = True

    if spec.version >= 7:
        bits = _version_info_bits(spec.version)
        for idx in range(18):
            bit = bool((bits >> idx) & 1)
            row = idx // 3
            col = size - 11 + (idx % 3)
            grid[row][col] = bit
            grid[col][row] = bit

    is_function = [[cell is not None for cell in row] for row in grid]
    return grid, is_function


def _place_data_bits(
    grid: list[list[bool | None]],
    is_function: list[list[bool]],
    codewords: Sequence[int],
) -> list[list[bool]]:
    size = len(grid)
    bits = [(byte >> shift) & 1 for byte in codewords for shift in range(7, -1, -1)]
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_function[row][c]:
                    grid[row][c] = bool(bits[bit_idx]) if bit_idx < len(bits) else False
                    bit_idx += 1
        upward = not upward
        col -= 2
    return [[bool(cell) for cell in row] for row in grid]


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask == 5:
        return ((r * c) % 2) + ((r * c) % 3) == 0
    if mask == 6:
        return (((r * c) % 2) + ((r * c) % 3)) % 2 == 0
    return (((r + c) % 2) + ((r * c) % 3)) % 2 == 0


def _apply_format_info(matrix: list[list[bool]], mask: int) -> None:
    size = len(matrix)
    bits = _format_info_bits(mask)
    for i in range(6):
        matrix[i][8] = bool((bits >> i) & 1)
    matrix[7][8] = bool((bits >> 6) & 1)
    matrix[8][8] = bool((bits >> 7) & 1)
    matrix[8][7] = bool((bits >> 8) & 1)
    for i in range(9, 15):
        matrix[8][14 - i] = bool((bits >> i) & 1)

    for i in range(8):
        matrix[8][size - 1 - i] = bool((bits >> i) & 1)
    for i in range(8, 15):
        matrix[size - 15 + i][8] = bool((bits >> i) & 1)


def _line_penalty(line: Sequence[bool]) -> int:
    penalty = 0
    run_len = 1
    for i in range(1, len(line)):
        if line[i] == line[i - 1]:
            run_len += 1
        else:
            if run_len >= 5:
                penalty += 3 + (run_len - 5)
            run_len = 1
    if run_len >= 5:
        penalty += 3 + (run_len - 5)

    p1 = (True, False, True, True, True, False, True, False, False, False, False)
    p2 = (False, False, False, False, True, False, True, True, True, False, True)
    for i in range(len(line) - 10):
        window = tuple(line[i : i + 11])
        if window in (p1, p2):
            penalty += 40
    return penalty


def _penalty_score(matrix: list[list[bool]]) -> int:
    size = len(matrix)
    score = sum(_line_penalty(row) for row in matrix)
    for c in range(size):
        score += _line_penalty([matrix[r][c] for r in range(size)])
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3
    dark = sum(1 for row in matrix for cell in row if cell)
    total = size * size
    ratio = abs(dark * 100 - total * 50) // (total * 5)
    return score + ratio * 10


def encode_qr_matrix(data: str) -> tuple[tuple[bool, ...], ...]:
    """Encode ``data`` (UTF-8) into a square boolean matrix (True = dark module)."""
    payload = data.encode("utf-8")
    spec = _select_spec(payload)
    codewords = _interleave_codewords(_encode_data_codewords(payload, spec), spec)
    base_grid, is_function = _build_base_grid(spec)
    unmasked = _place_data_bits(base_grid, is_function, codewords)

    best_matrix: list[list[bool]] | None = None
    best_score = 10**9
    size = spec.size
    for mask in range(8):
        candidate = [
            [
                unmasked[r][c] ^ (not is_function[r][c] and _mask_bit(mask, r, c))
                for c in range(size)
            ]
            for r in range(size)
        ]
        _apply_format_info(candidate, mask)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_matrix = candidate

    assert best_matrix is not None
    return tuple(tuple(row) for row in best_matrix)


def render_qr_svg(data: str, *, quiet_zone: int = 4) -> str:
    """Render ``data`` as a standalone crisp SVG QR code."""
    if quiet_zone < 0:
        raise CodedValueError("quiet_zone must be non-negative", code="qr_quiet_zone_invalid")
    matrix = encode_qr_matrix(data)
    size = len(matrix)
    dim = size + quiet_zone * 2
    commands: list[str] = []
    for r, row in enumerate(matrix):
        y = r + quiet_zone
        c = 0
        while c < size:
            if not row[c]:
                c += 1
                continue
            start = c
            while c < size and row[c]:
                c += 1
            width = c - start
            commands.append(f"M{start + quiet_zone} {y}h{width}v1h-{width}z")
    path_d = "".join(commands)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        'role="img" aria-label="QR code" shape-rendering="crispEdges">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#000000"/>'
        "</svg>"
    )


def render_qr_terminal(data: str, *, quiet_zone: int = 2, invert: bool = False) -> str:
    """Render ``data`` as compact Unicode half-block terminal QR art."""
    if quiet_zone < 0:
        raise CodedValueError("quiet_zone must be non-negative", code="qr_quiet_zone_invalid")
    matrix = encode_qr_matrix(data)
    size = len(matrix)
    dim = size + quiet_zone * 2
    padded = [
        [
            matrix[r - quiet_zone][c - quiet_zone]
            if quiet_zone <= r < quiet_zone + size and quiet_zone <= c < quiet_zone + size
            else False
            for c in range(dim)
        ]
        for r in range(dim)
    ]

    def _dark(r: int, c: int) -> bool:
        val = padded[r][c] if r < dim else False
        return (not val) if invert else val

    lines: list[str] = []
    for r in range(0, dim, 2):
        chars: list[str] = []
        for c in range(dim):
            top = _dark(r, c)
            bottom = _dark(r + 1, c)
            if top and bottom:
                chars.append("█")
            elif top:
                chars.append("▀")
            elif bottom:
                chars.append("▄")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return "\n".join(lines)

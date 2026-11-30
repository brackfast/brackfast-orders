"""Ed25519 signature verification (RFC 8032), for the signed updates (updates.py). Verify only: releases are signed
with ../company/tools/sign_release.py (the private key never ships).

The point arithmetic is the reference implementation of RFC 8032, section 6 (Copyright (c) IETF Trust and the
persons identified as the document authors; the Revised BSD License of the IETF Trust Legal Provisions, which RFC
8032 refers to; its text is in about.py and THIRD-PARTY-LICENSES.txt). Pure Python: one check takes a few tens of
milliseconds, once per update.
"""
from __future__ import annotations

import hashlib

_P = 2 ** 255 - 19
_Q = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _add(a: tuple, b: tuple) -> tuple:
	x = (a[1] - a[0]) * (b[1] - b[0]) % _P
	y = (a[1] + a[0]) * (b[1] + b[0]) % _P
	c = 2 * a[3] * b[3] * _D % _P
	d = 2 * a[2] * b[2] % _P
	e, f, g, h = y - x, d - c, d + c, y + x
	return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _mul(s: int, point: tuple) -> tuple:
	result = (0, 1, 1, 0)                            # the neutral element
	while s > 0:
		if s & 1:
			result = _add(result, point)
		point = _add(point, point)
		s >>= 1
	return result


def _equal(a: tuple, b: tuple) -> bool:
	return (a[0] * b[2] - b[0] * a[2]) % _P == 0 and (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int) -> int | None:
	if y >= _P:
		return None
	x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P)
	if x2 == 0:
		return None if sign else 0
	x = pow(x2, (_P + 3) // 8, _P)
	if (x * x - x2) % _P != 0:
		x = x * _SQRT_M1 % _P
	if (x * x - x2) % _P != 0:
		return None
	if (x & 1) != sign:
		x = _P - x
	return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _decompress(s: bytes) -> tuple | None:
	if len(s) != 32:
		return None
	y = int.from_bytes(s, "little")
	sign = y >> 255
	y &= (1 << 255) - 1
	x = _recover_x(y, sign)
	return None if x is None else (x, y, 1, x * y % _P)


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
	"""Whether ``signature`` is the Ed25519 signature of ``message`` by the key ``public_key`` (32 bytes)."""
	if len(public_key) != 32 or len(signature) != 64:
		return False
	a = _decompress(public_key)
	r = _decompress(signature[:32])
	if a is None or r is None:
		return False
	s = int.from_bytes(signature[32:], "little")
	if s >= _Q:
		return False
	h = int.from_bytes(hashlib.sha512(signature[:32] + public_key + message).digest(), "little") % _Q
	return _equal(_mul(s, _G), _add(r, _mul(h, a)))

"""The signature check of the updates: RFC 8032's test vectors, a bad signature, and (with cryptography installed)
signatures made the way tools/sign_release.py makes them."""
import pytest

from brackfast_orders import ed25519

# RFC 8032, 7.1: TEST 1, 2, 3 (public key, message, signature)
VECTORS = [
	("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
	"e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
	("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
	"92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
	("fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025", "af82",
	"6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a"),
]


@pytest.mark.parametrize("public, message, signature", VECTORS)
def test_rfc8032_vectors(public, message, signature):
	assert ed25519.verify(bytes.fromhex(public), bytes.fromhex(message), bytes.fromhex(signature))


def test_wrong_message_key_or_signature_fails():
	public, message, signature = (bytes.fromhex(x) for x in VECTORS[1])
	assert not ed25519.verify(public, message + b"x", signature)                # another message
	assert not ed25519.verify(bytes.fromhex(VECTORS[0][0]), message, signature)  # another key
	bad = bytearray(signature)
	bad[10] ^= 1
	assert not ed25519.verify(public, message, bytes(bad))                       # a changed signature
	assert not ed25519.verify(public, message, signature[:63])                   # too short
	assert not ed25519.verify(b"\x00" * 31, message, signature)


def test_signatures_of_the_signing_library():
	crypto = pytest.importorskip("cryptography.hazmat.primitives.asymmetric.ed25519")
	from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
	key = crypto.Ed25519PrivateKey.generate()
	public = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
	for message in (b"", b"brackfast-release-v1\nbrackfast-0.3.0-20261201-windows.zip\n" + b"ab" * 32, bytes(range(256)) * 9):
		assert ed25519.verify(public, message, key.sign(message))
		assert not ed25519.verify(public, message + b"!", key.sign(message))

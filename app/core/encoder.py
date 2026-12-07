"""Turn a Snowflake ID into a short code: SHA-256 hash -> base62 -> first N characters.

Why hash instead of base62(snowflake) directly?
  * base62 of a 64-bit ID is 11 characters; we want 7.
  * Sequential IDs are guessable; hashed codes are not.

Truncating a hash CAN collide (62^7 ~ 3.5 trillion codes; 50% chance of at least one
collision after ~2.2 million links). So the database keeps a UNIQUE index on the code
and the shortener retries with a fresh Snowflake ID when an insert collides.
"""
import hashlib
import math

BASE62_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def base62_encode(number: int) -> str:
    if number < 0:
        raise ValueError("number must be non-negative")
    if number == 0:
        return BASE62_ALPHABET[0]
    chars = []
    while number:
        number, rem = divmod(number, 62)
        chars.append(BASE62_ALPHABET[rem])
    return "".join(reversed(chars))


def snowflake_to_short_code(snowflake_id: int, length: int = 7) -> str:
    digest = hashlib.sha256(snowflake_id.to_bytes(8, "big")).digest()
    # Read the first 8 bytes of the digest as a number and keep `length` base62 digits.
    # Taking it modulo 62^length is exactly "the first `length` characters" of a
    # fixed-width base62 hash, and keeps every code equally likely.
    value = int.from_bytes(digest[:8], "big") % (62 ** length)
    return base62_encode(value).rjust(length, BASE62_ALPHABET[0])


def collision_probability(num_links: int, length: int = 7) -> float:
    """Birthday-problem estimate of at least one collision among num_links codes."""
    space = 62 ** length
    return 1 - math.exp(-num_links * (num_links - 1) / (2 * space))

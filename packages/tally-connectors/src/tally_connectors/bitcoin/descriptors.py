"""Output descriptors from extended public keys, with no bitcoin library.

Bitcoin Core does every cryptographic thing (checksums, derivation, scanning);
this module only turns what wallets export — an `xpub…`, a SLIP-132 `zpub…`, an
origin-prefixed `[fp/84h/0h/0h]xpub…`, or several keys for a multisig — into
the pair of ranged descriptors Core wants (receive `/0/*`, change `/1/*`).

SLIP-132 prefixes are just different BIP32 version bytes over the same key
material, so they are re-encoded to `xpub`/`tpub` with base58check (`hashlib`)
and their prefix decides the script type: zpub → wpkh, ypub → sh(wpkh),
Zpub → wsh(sortedmulti), Ypub → sh(wsh(sortedmulti)). A bare xpub says nothing
about the script type; native segwit (wpkh) is what modern wallets export it
for, so that is the default, overridable with an explicit script type.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

SCRIPT_TYPES = ("pkh", "sh-wpkh", "wpkh", "tr", "sh", "wsh", "sh-wsh")
SINGLE_KEY = ("pkh", "sh-wpkh", "wpkh", "tr")
MAX_P2SH_KEYS = 15  # A redeem script is 3 + 34 bytes per key, and P2SH allows 520.
MULTI_KEY = ("sh", "wsh", "sh-wsh")

_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {c: i for i, c in enumerate(_ALPHABET)}

# version bytes -> (prefix, network, script hint). None = the prefix is script-agnostic.
_VERSIONS: dict[int, tuple[str, str, str | None]] = {
    0x0488B21E: ("xpub", "main", None),
    0x049D7CB2: ("ypub", "main", "sh-wpkh"),
    0x04B24746: ("zpub", "main", "wpkh"),
    0x0295B43F: ("Ypub", "main", "sh-wsh"),
    0x02AA7ED3: ("Zpub", "main", "wsh"),
    0x043587CF: ("tpub", "test", None),
    0x044A5262: ("upub", "test", "sh-wpkh"),
    0x045F1CF6: ("vpub", "test", "wpkh"),
    0x024289EF: ("Upub", "test", "sh-wsh"),
    0x02575483: ("Vpub", "test", "wsh"),
}
_CANONICAL = {"main": 0x0488B21E, "test": 0x043587CF}
_KEY_RE = re.compile(r"^(?P<origin>\[[0-9A-Fa-f]{8}(?:/\d+['hH]?)*\])?(?P<key>[1-9A-HJ-NP-Za-km-z]+)(?P<tail>/.*)?$")
_TAILS = {"", "/*", "/0/*", "/<0;1>/*"}
_PUBKEY_IN_DESC = re.compile(r"[1-9A-HJ-NP-Za-km-z]{100,120}")
_DESC_INPUT = "0123456789()[],'/*abcdefgh@:$%{}IJKLMNOPQRSTUVWXYZ&+-.;<=>?!^_|~ijklmnopqrstuvwxyzABCDEFGH`#\"\\ "
_DESC_OUTPUT = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_DESC_GENERATORS = (0xF5DEE51989, 0xA9FDCA3312, 0x1BAB10E32D, 0x3706B1677A, 0x644D626FFD)


class DescriptorError(ValueError):
    """User-facing: the key or descriptor cannot be used as given."""


@dataclass(frozen=True)
class Key:
    key: str  # canonical xpub/tpub, with the origin prefix if one was given
    network: str  # "main" or "test" (testnet, signet and regtest all use tpub)
    hint: str | None  # script type implied by a SLIP-132 prefix
    depth: int  # serialized BIP32 depth; 0 is a master key, regardless of any pasted origin label


def b58decode_check(s: str) -> bytes:
    n = 0
    for c in s:
        try:
            n = n * 58 + _INDEX[c]
        except KeyError as e:
            raise DescriptorError(f"invalid base58 character {c!r}") from e
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    raw = b"\0" * (len(s) - len(s.lstrip("1"))) + raw
    payload, check = raw[:-4], raw[-4:]
    if hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4] != check:
        raise DescriptorError("bad base58 checksum — the key was mistyped or truncated")
    return payload


def b58encode_check(payload: bytes) -> str:
    raw = payload + hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    n = int.from_bytes(raw, "big")
    out = ""
    while n:
        n, r = divmod(n, 58)
        out = _ALPHABET[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def normalize_key(text: str) -> Key:
    """Parse one extended public key as a wallet exports it; re-encode SLIP-132 prefixes to xpub/tpub."""
    m = _KEY_RE.match(text.strip())
    if not m:
        raise DescriptorError(f"{text[:12]}… is not an extended public key")
    if m["tail"] and m["tail"] not in _TAILS:
        raise DescriptorError(
            f"unexpected derivation suffix {m['tail']!r}; give the bare key (tally appends /0/* and /1/*)"
        )
    key = m["key"]
    if re.match(r"^[xyzYZtuvUV]prv", key):
        raise DescriptorError("that is a private key (…prv); tally only takes public keys (xpub/ypub/zpub/tpub…)")
    payload = b58decode_check(key)
    if len(payload) != 78:
        raise DescriptorError(f"{key[:8]}… is not a BIP32 extended key")
    version = int.from_bytes(payload[:4], "big")
    if version not in _VERSIONS:
        raise DescriptorError(f"{key[:8]}… has an unknown extended-key prefix")
    _, network, hint = _VERSIONS[version]
    canonical = b58encode_check(_CANONICAL[network].to_bytes(4, "big") + payload[4:])
    return Key(key=(m["origin"] or "") + canonical, network=network, hint=hint, depth=payload[4])


def _check_p2sh_key_count(count: int) -> None:
    if count > MAX_P2SH_KEYS:
        raise DescriptorError(
            f"Legacy P2SH multisig allows at most {MAX_P2SH_KEYS} public keys, and this has {count}. "
            "A wallet with this many keys uses native or nested SegWit multisig."
        )


def has_root_key(keys: list[str]) -> bool:
    """Only flag a serialized master xpub. Origin text alone can be inaccurate or use a nonstandard path."""
    return any(normalize_key(key).depth == 0 for key in keys)


def build_descriptors(keys: list[str], *, threshold: int | None = None, script: str | None = None) -> tuple[str, str]:
    """(receive, change) descriptors for one wallet, without checksums (Core adds those)."""
    if not keys:
        raise DescriptorError("at least one extended public key is required")
    parsed = [normalize_key(k) for k in keys]
    networks = {k.network for k in parsed}
    if len(networks) > 1:
        raise DescriptorError("keys are for different networks (mainnet xpub/ypub/zpub vs testnet tpub/upub/vpub)")
    hints = {k.hint for k in parsed if k.hint}
    if script is None:
        if len(hints) > 1:
            raise DescriptorError(f"keys imply different script types ({', '.join(sorted(hints))}); pass --script")
        script = next(iter(hints)) if hints else ("wpkh" if len(parsed) == 1 else "wsh")
    if script not in SCRIPT_TYPES:
        raise DescriptorError(f"unknown script type {script!r}; one of {', '.join(SCRIPT_TYPES)}")
    if script in SINGLE_KEY:
        if len(parsed) != 1:
            raise DescriptorError(f"{script} takes exactly one key; multisig needs --script sh, wsh or sh-wsh")
        if threshold not in (None, 1):
            raise DescriptorError("--threshold only applies to multisig (sh / wsh / sh-wsh)")
    else:
        if len(parsed) < 2:
            raise DescriptorError(f"{script} is multisig and needs at least two keys")
        if threshold is None:
            raise DescriptorError(
                f"--threshold N is required for a {len(parsed)}-key multisig (e.g. 2 for 2-of-{len(parsed)})"
            )
        if not 1 <= threshold <= len(parsed):
            raise DescriptorError(f"--threshold must be between 1 and {len(parsed)}")
        if script == "sh":
            _check_p2sh_key_count(len(parsed))

    def inner(branch: int) -> str:
        paths = [f"{k.key}/{branch}/*" for k in parsed]
        return paths[0] if script in SINGLE_KEY else f"sortedmulti({threshold},{','.join(paths)})"

    def wrap(x: str) -> str:
        return {
            "pkh": f"pkh({x})",
            "wpkh": f"wpkh({x})",
            "sh-wpkh": f"sh(wpkh({x}))",
            "tr": f"tr({x})",
            "sh": f"sh({x})",
            "wsh": f"wsh({x})",
            "sh-wsh": f"sh(wsh({x}))",
        }[script]

    return wrap(inner(0)), wrap(inner(1))


def check_descriptor(desc: str) -> str:
    """Validate a user-supplied descriptor's shape (Core validates the rest); returns it stripped."""
    desc = desc.strip()
    if not desc or "(" not in desc:
        raise DescriptorError(f"{desc[:20]!r} is not an output descriptor")
    if "<" in desc or ">" in desc:
        if "<0;1>" not in desc or "<" in desc.replace("<0;1>", "") or ">" in desc.replace("<0;1>", ""):
            raise DescriptorError("only receive/change multipath <0;1> is supported")
    if re.search(r"[xyzYZtuvUV]prv[1-9A-HJ-NP-Za-km-z]{20}", desc):
        raise DescriptorError("descriptor contains a private key; tally only takes public (watch-only) descriptors")
    if "*" not in desc:
        raise DescriptorError("descriptor is not ranged (no /*); a wallet needs a ranged descriptor")
    if re.match(r"sh\((?:sorted)?multi\(", desc):
        # The threshold and each key are separated by one comma; key origins and paths contain none.
        _check_p2sh_key_count(desc.count(","))
    return desc


def _descriptor_checksum(body: str) -> str:
    """BIP 380 checksum for checking a multipath export before its branches are split."""
    symbols: list[int] = []
    groups: list[int] = []
    for char in body:
        position = _DESC_INPUT.find(char)
        if position < 0:
            raise DescriptorError("descriptor contains a character outside the checksum alphabet")
        symbols.append(position & 31)
        groups.append(position >> 5)
        if len(groups) == 3:
            symbols.append(groups[0] * 9 + groups[1] * 3 + groups[2])
            groups.clear()
    if groups:
        symbols.append(groups[0] if len(groups) == 1 else groups[0] * 3 + groups[1])
    checksum = 1
    for value in [*symbols, *([0] * 8)]:
        top = checksum >> 35
        checksum = ((checksum & 0x7FFFFFFFF) << 5) ^ value
        for index, generator in enumerate(_DESC_GENERATORS):
            if (top >> index) & 1:
                checksum ^= generator
    checksum ^= 1
    return "".join(_DESC_OUTPUT[(checksum >> (5 * (7 - index))) & 31] for index in range(8))


def descriptor_pair(values: list[str]) -> tuple[str, str]:
    """Expand one receive/change multipath descriptor, or validate an explicit pair."""
    if len(values) == 1:
        if "<0;1>" not in values[0]:
            if "<" in values[0] or ">" in values[0]:
                check_descriptor(values[0])
            raise DescriptorError("give receive and change descriptors, or one <0;1> multipath descriptor")
        desc = check_descriptor(values[0])
        # A checksum belongs to the unsplit descriptor. Verify it before Core checksums each expanded branch.
        body, marker, supplied_checksum = desc.partition("#")
        if marker and _descriptor_checksum(body) != supplied_checksum:
            raise DescriptorError("bad descriptor checksum")
        return body.replace("<0;1>", "0"), body.replace("<0;1>", "1")
    if len(values) != 2:
        raise DescriptorError("give receive and change descriptors, or one <0;1> multipath descriptor")
    receive, change = (check_descriptor(value) for value in values)
    if "<0;1>" in receive or "<0;1>" in change:
        raise DescriptorError("give one multipath descriptor, or separate receive and change descriptors")
    return receive, change


def route_descriptor_inputs(keys: list[str], descriptors: list[str]) -> tuple[list[str], list[str]]:
    """A full descriptor pasted in a public-key field uses the existing descriptor import path."""
    if keys and not descriptors and all("(" in key for key in keys):
        return [], keys
    return keys, descriptors


def has_root_key_in_descriptors(descriptors: list[str]) -> bool:
    """Check serialized BIP32 depth inside full descriptors, ignoring untrusted origin labels."""
    for desc in descriptors:
        for key in _PUBKEY_IN_DESC.findall(desc):
            try:
                if normalize_key(key).depth == 0:
                    return True
            except DescriptorError:
                continue
    return False


def canonical(desc: str) -> str:
    """Comparison form: no checksum, hardened markers as h (Core prints ' in listdescriptors)."""
    return desc.split("#", 1)[0].strip().replace("'", "h")


def network_of(desc: str) -> str | None:
    """Network implied by the extended keys in a descriptor, or None if it has none."""
    networks: set[str] = set()
    for key in _PUBKEY_IN_DESC.findall(desc):
        try:
            networks.add(normalize_key(key).network)
        except DescriptorError:
            continue
    if len(networks) > 1:
        raise DescriptorError("descriptor mixes mainnet and testnet keys")
    return next(iter(networks), None)


def network_for_chain(chain: str) -> str:
    """Bitcoin Core's `getblockchaininfo().chain` -> the key network it expects."""
    return "main" if chain == "main" else "test"

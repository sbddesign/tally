import pytest
from tally_connectors.bitcoin.descriptors import (
    DescriptorError,
    _descriptor_checksum,
    b58decode_check,
    b58encode_check,
    build_descriptors,
    canonical,
    check_descriptor,
    descriptor_pair,
    has_root_key,
    has_root_key_in_descriptors,
    network_for_chain,
    network_of,
    normalize_key,
)

# BIP84 test vector (mnemonic "abandon ... about", account 0): the zpub and its plain-xpub encoding.
ZPUB = "zpub6rFR7y4Q2AijBEqTUquhVz398htDFrtymD9xYYfG1m4wAcvPhXNfE3EfH1r1ADqtfSdVCToUG868RvUUkgDKf31mGDtKsAYz2oz2AGutZYs"
XPUB = "xpub6CatWdiZiodmUeTDp8LT5or8nmbKNcuyvz7WyksVFkKB4RHwCD3XyuvPEbvqAQY3rAPshWcMLoP2fMFMKHPJ4ZeZXYVUhLv1VMrjPC7PW6V"
TPUB = "tpubD6NzVbkrYhZ4XgiXtGrdW5XDAPFCL9h7we1vwNCpn8tGbBcgfVYjXyhWo4E1xkh56hjod1RhGjxbaTLV3X4FyWuejifB9jusQ46QzG87VKp"
XPRV = "xprv9s21ZrQH143K3QTDL4LXw2F7HEK3wJUD2nW2nRk4stbPy6cq3jPPqjiChkVvvNKmPGJxWUtg6LnF5kejMRNNU3TGtRBeJgk33yuGBxrMPHi"


def test_slip132_zpub_reencodes_to_xpub_and_implies_wpkh():
    k = normalize_key(ZPUB)
    assert (k.key, k.network, k.hint) == (XPUB, "main", "wpkh")
    assert normalize_key(XPUB).hint is None
    assert normalize_key(TPUB).network == "test"


def test_origin_prefix_and_harmless_suffixes_are_accepted():
    assert normalize_key(f"[d34db33f/84h/0h/0h]{ZPUB}").key == f"[d34db33f/84h/0h/0h]{XPUB}"
    assert normalize_key(f"{ZPUB}/<0;1>/*").key == XPUB
    with pytest.raises(DescriptorError, match="suffix"):
        normalize_key(f"{ZPUB}/5/*")


def test_serialized_depth_identifies_root_key_without_flagging_normal_account_origins():
    payload = bytearray(b58decode_check(XPUB))
    assert normalize_key(f"[d34db33f/84h/0h/0h]{XPUB}").depth == 3
    assert not has_root_key([f"[d34db33f/84h/0h/0h]{XPUB}"])
    payload[4:13] = b"\0" * 9  # BIP32 master depth, parent fingerprint and child number
    root = b58encode_check(bytes(payload))
    assert has_root_key([f"[d34db33f/45h/0h/0h]{root}"])
    assert has_root_key_in_descriptors([f"wpkh([d34db33f/45h/0h/0h]{root}/<0;1>/*)"])
    assert not has_root_key_in_descriptors([f"wpkh({XPUB}/<0;1>/*)"])


def test_bad_input_is_rejected_with_a_reason():
    with pytest.raises(DescriptorError, match="checksum"):
        normalize_key(ZPUB[:-1] + "t")
    with pytest.raises(DescriptorError, match="private key"):
        normalize_key(XPRV)
    with pytest.raises(DescriptorError, match="not an extended public key"):
        normalize_key("bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu")


def test_single_sig_descriptors():
    assert build_descriptors([ZPUB]) == (f"wpkh({XPUB}/0/*)", f"wpkh({XPUB}/1/*)")
    assert build_descriptors([XPUB])[0] == f"wpkh({XPUB}/0/*)"  # bare xpub defaults to native segwit
    assert build_descriptors([XPUB], script="pkh")[0] == f"pkh({XPUB}/0/*)"
    assert build_descriptors([XPUB], script="sh-wpkh")[1] == f"sh(wpkh({XPUB}/1/*))"
    assert build_descriptors([XPUB], script="tr")[0] == f"tr({XPUB}/0/*)"
    with pytest.raises(DescriptorError, match="exactly one key"):
        build_descriptors([XPUB, XPUB], script="tr")


def test_multisig_descriptors():
    k1, k2 = XPUB, f"[aabbccdd/48h/0h/0h/2h]{XPUB}"
    recv, change = build_descriptors([k1, k2], threshold=2)
    assert recv == f"wsh(sortedmulti(2,{k1}/0/*,{k2}/0/*))"
    assert change == f"wsh(sortedmulti(2,{k1}/1/*,{k2}/1/*))"
    assert build_descriptors([k1, k2], threshold=1, script="sh-wsh")[0].startswith("sh(wsh(sortedmulti(1,")
    assert build_descriptors([k1, k2], threshold=2, script="sh") == (
        f"sh(sortedmulti(2,{k1}/0/*,{k2}/0/*))",
        f"sh(sortedmulti(2,{k1}/1/*,{k2}/1/*))",
    )
    with pytest.raises(DescriptorError, match="--threshold N is required"):
        build_descriptors([k1, k2])
    with pytest.raises(DescriptorError, match="between 1 and 2"):
        build_descriptors([k1, k2], threshold=3)
    with pytest.raises(DescriptorError, match="at least two keys"):
        build_descriptors([k1], script="wsh")
    with pytest.raises(DescriptorError, match="different networks"):
        build_descriptors([XPUB, TPUB], threshold=1)


def test_user_descriptor_shape_checks():
    assert _descriptor_checksum("raw(deadbeef)") == "89f8spxm"  # BIP 380 published vector
    assert check_descriptor(f" wpkh({XPUB}/0/*) ") == f"wpkh({XPUB}/0/*)"
    multipath = f"wpkh({XPUB}/<0;1>/*)"
    assert descriptor_pair([f"{multipath}#{_descriptor_checksum(multipath)}"]) == (
        f"wpkh({XPUB}/0/*)",
        f"wpkh({XPUB}/1/*)",
    )
    with pytest.raises(DescriptorError, match="bad descriptor checksum"):
        descriptor_pair([f"{multipath}#aaaaaaaa"])
    assert descriptor_pair([f"sh(sortedmulti(2,{XPUB}/<0;1>/*,{XPUB}/<0;1>/*))"]) == (
        f"sh(sortedmulti(2,{XPUB}/0/*,{XPUB}/0/*))",
        f"sh(sortedmulti(2,{XPUB}/1/*,{XPUB}/1/*))",
    )
    with pytest.raises(DescriptorError, match="only receive/change multipath"):
        descriptor_pair([f"wpkh({XPUB}/<1;0>/*)"])
    with pytest.raises(DescriptorError, match="give one multipath"):
        descriptor_pair([f"wpkh({XPUB}/<0;1>/*)", f"wpkh({XPUB}/1/*)"])
    with pytest.raises(DescriptorError, match="private key"):
        check_descriptor(f"wpkh({XPRV}/0/*)")
    with pytest.raises(DescriptorError, match="ranged"):
        check_descriptor(f"wpkh({XPUB}/0/5)")


def test_canonical_and_network():
    assert canonical(f"wpkh([d34db33f/84'/0'/0']{XPUB}/0/*)#abcd1234") == f"wpkh([d34db33f/84h/0h/0h]{XPUB}/0/*)"
    assert network_of(f"wpkh({XPUB}/0/*)") == "main"
    assert network_of(f"wpkh({TPUB}/0/*)") == "test"
    assert network_of("addr(bc1qcr8te4kr609gcawutmrza0j4xv80jy8z306fyu)") is None
    assert network_for_chain("main") == "main"
    assert network_for_chain("regtest") == network_for_chain("signet") == "test"


def test_legacy_p2sh_multisig_stops_at_fifteen_keys():
    k = f"[d34db33f/48h/1h/0h/0h]{TPUB}"
    assert build_descriptors([k] * 15, threshold=2, script="sh")[0].startswith("sh(sortedmulti(2,")
    with pytest.raises(DescriptorError, match="at most 15 public keys, and this has 16"):
        build_descriptors([k] * 16, threshold=2, script="sh")
    assert build_descriptors([k] * 16, threshold=2, script="wsh")[0].startswith("wsh(sortedmulti(2,")
    assert build_descriptors([k] * 16, threshold=2, script="sh-wsh")[0].startswith("sh(wsh(sortedmulti(2,")

    keys = ",".join([f"{k}/<0;1>/*"] * 16)
    for inner in ("sortedmulti", "multi"):
        with pytest.raises(DescriptorError, match="this has 16"):
            descriptor_pair([f"sh({inner}(2,{keys}))"])
    assert descriptor_pair([f"wsh(sortedmulti(2,{keys}))"])
    fifteen = ",".join([f"{k}/<0;1>/*"] * 15)
    assert descriptor_pair([f"sh(sortedmulti(2,{fifteen}))"])

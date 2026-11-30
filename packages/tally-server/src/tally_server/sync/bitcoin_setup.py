"""`tally-server bitcoin add`: xpub(s) -> descriptors -> watch-only wallet in Bitcoin Core -> registered connector.

The descriptor import (and the rescan it triggers) blocks for as long as the
rescan takes, hours on a full node. The CLI and the browser's background worker
share this implementation. The connector's `imported` flag flips to true only once Core has
confirmed every descriptor; until then syncs refuse. Re-running the command
resumes: it waits on a rescan already in progress, or re-imports (idempotent)
if the earlier run was interrupted.
"""

from __future__ import annotations

import datetime as dt
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any

from tally_connectors.base import ConnectorError
from tally_connectors.bitcoin.client import DEFAULT_RPC_URL, BitcoinRpc, parse_auth
from tally_connectors.bitcoin.connector import (
    PROBE_TIMEOUT,
    core_activity,
    create_wallet,
    ensure_ready,
    first_receive_address,
    foreign_descriptors,
    import_descriptors,
    rescan_progress,
)
from tally_connectors.bitcoin.descriptors import (
    DescriptorError,
    build_descriptors,
    descriptor_pair,
    has_root_key,
    has_root_key_in_descriptors,
    network_for_chain,
    network_of,
    route_descriptor_inputs,
)

from ..errors import ApiError

MIN_CORE_VERSION = 240000  # descriptor wallets + resumable rescans
POLL_SECONDS = 2.0
ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def add_argparse(sub: Any) -> None:
    p = sub.add_parser("bitcoin", help="on-chain wallets via your own Bitcoin Core node")
    bsub = p.add_subparsers(dest="btc_cmd", required=True)
    a = bsub.add_parser(
        "add", help="register an on-chain wallet from its xpub(s); creates a watch-only wallet in Bitcoin Core"
    )
    a.add_argument("connector_id", help="short id, e.g. coldstorage (becomes the Core wallet name tally-<id>)")
    a.add_argument(
        "--xpub",
        action="append",
        default=[],
        metavar="KEY",
        help="extended public key (xpub/ypub/zpub/tpub…, optional [fingerprint/path] origin); repeat for multisig",
    )
    a.add_argument("--threshold", type=int, metavar="M", help="M for an M-of-N multisig")
    a.add_argument(
        "--script",
        choices=("pkh", "sh-wpkh", "wpkh", "tr", "sh", "wsh", "sh-wsh"),
        help="script type; implied by ypub/zpub prefixes, default wpkh (native segwit) for a bare xpub",
    )
    a.add_argument(
        "--descriptor",
        action="append",
        default=[],
        metavar="DESC",
        help="receive then change descriptors, or one <0;1> multipath descriptor, instead of --xpub",
    )
    a.add_argument("--wallet", metavar="NAME", help="attach to a watch-only wallet that already exists in Bitcoin Core")
    a.add_argument("--birthday", metavar="YYYY-MM-DD", help="rescan from this date (default: from genesis)")
    a.add_argument(
        "--min-confirmations", type=int, default=1, help="confirmations before a transaction is posted (default 1)"
    )
    a.add_argument("--rpc-url", default=DEFAULT_RPC_URL, help=f"Bitcoin Core RPC (default {DEFAULT_RPC_URL})")
    a.add_argument("--rpc-auth", metavar="USER:PASS", help="rpcuser:rpcpassword, or @/path/to/file holding it")
    a.add_argument(
        "--cookie-file", metavar="PATH", help="Bitcoin Core's .cookie, re-read on every sync (survives restarts)"
    )
    a.add_argument("--name", help="display name (default: the connector id)")


def bitcoin_add(sync: Any, settings: Any, args: Any, *, out=print) -> int:
    try:
        with sync.connection_lock(args.connector_id):
            from .retirement import check_reconnect

            check_reconnect(sync, args.connector_id, "bitcoin")
            return _add(sync, settings, args, out)
    except (ConnectorError, DescriptorError, ValueError, ApiError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        out("\ninterrupted — Bitcoin Core keeps rescanning on its own; re-run this command to resume waiting")
        return 1


def prepare(args: Any) -> tuple[BitcoinRpc, dict, str, bool]:
    """Check input and Core wallet identity before saving a feed or starting a rescan.

    An existing on-disk wallet may be loaded to inspect it, but this creates no wallet or descriptors.
    """
    cid = args.connector_id
    if not ID_RE.match(cid):
        raise ValueError("connector id may only contain letters, digits, - and _")
    secret = args.rpc_auth or ""
    if secret.startswith("@"):
        secret = Path(secret[1:]).read_text(encoding="utf-8").strip()
    if not secret and not args.cookie_file:
        raise ValueError("give --rpc-auth rpcuser:rpcpassword (or @/path/.cookie), or --cookie-file PATH")
    birthday = dt.date.fromisoformat(args.birthday) if args.birthday else None
    rpc = BitcoinRpc(args.rpc_url, None if args.cookie_file else parse_auth(secret), cookie_file=args.cookie_file)

    try:
        return _prepare_wallet(args, rpc, secret, birthday)
    except BaseException:
        rpc.http.close()
        raise


def _prepare_wallet(args, rpc, secret, birthday):
    cid = args.connector_id
    version = int(rpc.call("getnetworkinfo").get("version") or 0)
    if version < MIN_CORE_VERSION:
        raise ConnectorError(f"Bitcoin Core {version} is too old; tally needs 24.0 or newer (descriptor wallets)")
    chain = str(rpc.call("getblockchaininfo").get("chain"))
    keys, supplied_descriptors = route_descriptor_inputs(args.xpub, args.descriptor)

    if args.wallet:
        if keys or supplied_descriptors:
            raise ValueError("--wallet attaches to an existing wallet; do not combine it with --xpub or --descriptor")
        wallet_name, descriptors = args.wallet, []
    else:
        if keys and supplied_descriptors:
            raise ValueError("choose --xpub or --descriptor, not both")
        if supplied_descriptors:
            descriptors = list(descriptor_pair(supplied_descriptors))
        elif keys:
            descriptors = list(build_descriptors(keys, threshold=args.threshold, script=args.script))
        else:
            raise ValueError("give --xpub KEY (repeat for multisig), --descriptor DESC, or --wallet NAME")
        for d in descriptors:
            net = network_of(d)
            if net and net != network_for_chain(chain):
                raise ConnectorError(f"the key is for {net}net but this node runs {chain}")
        checked = []
        for d in descriptors:
            info = rpc.call("getdescriptorinfo", descriptor=d)
            if info.get("hasprivatekeys"):
                raise ConnectorError("refusing to import a private key; give the public (xpub) form")
            if not info.get("isrange"):
                raise ConnectorError(f"{d[:40]}… is not a ranged descriptor")
            checked.append(str(info["descriptor"]))
        descriptors = checked
        wallet_name = f"tally-{cid}"

    if args.min_confirmations < 0:
        raise ValueError("--min-confirmations must be 0 or more")
    name = args.name or cid
    config = {
        "rpc_url": args.rpc_url,
        "cookie_file": args.cookie_file,
        "wallet": wallet_name,
        "name": name,
        "descriptors": descriptors,
        "birthday": birthday.isoformat() if birthday else None,
        "min_confirmations": args.min_confirmations,
        "imported": not descriptors,
    }
    if descriptors:
        config["first_receive_address"] = first_receive_address(rpc, descriptors[0])

    needs_create = False
    if wallet_name not in rpc.call("listwallets"):
        on_disk = {w.get("name") for w in rpc.call("listwalletdir").get("wallets", [])}
        if wallet_name in on_disk:
            rpc.call("loadwallet", filename=wallet_name)
        elif descriptors:
            needs_create = True
        else:
            raise ConnectorError(f"wallet {wallet_name!r} does not exist in Bitcoin Core")
    wallet = rpc.for_wallet(wallet_name)
    if not needs_create and wallet.call("getwalletinfo").get("private_keys_enabled", False):
        raise ConnectorError("tally requires a watch-only wallet with private keys disabled")
    if descriptors and not needs_create:
        # An existing tally wallet (an earlier run, or another set of keys under the same id) must hold
        # nothing but these descriptors: the import adds to a wallet, and a sync reads the whole wallet.
        _, extra = foreign_descriptors(wallet, descriptors)
        if extra:
            raise ConnectorError(
                "a watch-only wallet with different keys already uses this connection ID in Bitcoin Core; "
                "choose a different connection ID to connect these keys"
            )
    return rpc, config, secret, needs_create


def _add(sync: Any, settings: Any, args: Any, out) -> int:
    keys, supplied_descriptors = route_descriptor_inputs(args.xpub, args.descriptor)
    if (keys and has_root_key(keys)) or has_root_key_in_descriptors(supplied_descriptors):
        out(
            "warning: a supplied xpub is serialized at the root level, even if its origin label shows an account "
            "path. Tally derives /0/* and /1/* from it. Some Electrum standard-seed wallets use this path; "
            "compare the first receive address with the source wallet. If it differs, use account-level xpubs "
            "or --descriptor values before relying on an empty wallet."
        )
    rpc, config, secret, created = prepare(args)
    cid, name = args.connector_id, config["name"]
    wallet_name, descriptors = config["wallet"], config["descriptors"]
    if address := config.get("first_receive_address"):
        out(f"receive address #0: {address}")
        out("compare it with the source wallet; if it differs, press Ctrl-C and check the keys and script type")
    birthday = dt.date.fromisoformat(config["birthday"]) if config["birthday"] else None
    if created:
        create_wallet(rpc, wallet_name)
    wallet = rpc.for_wallet(wallet_name)
    if wallet.call("getwalletinfo").get("private_keys_enabled", False):
        raise ConnectorError("tally requires a watch-only wallet with private keys disabled")
    # Register before the long import so an interrupted rescan can be resumed by re-running the command.
    sync._register_locked("bitcoin", display_name=name, connector_id=cid, secret=secret, config=config)
    if created:
        out(f"created watch-only wallet {wallet_name!r} in Bitcoin Core")

    if descriptors:
        if rescan_progress(wallet) is not None:
            out("Bitcoin Core is already rescanning this wallet; waiting for it to finish …")
        else:
            out(
                f"importing descriptors and rescanning from {birthday or 'genesis'}; this can take a long time on a full node …"
            )
            _run_with_progress(wallet, lambda: import_descriptors(wallet, descriptors, birthday), out)
        _wait_for_rescan(wallet, out)
        config["imported"] = True
        ensure_ready(rpc, config)  # also checks the wallet really holds our descriptors
        sync._register_locked("bitcoin", display_name=name, connector_id=cid, secret=secret, config=config)
    else:
        ensure_ready(rpc, config)

    out(f"registered connector {cid!r} ({name}); wallet {wallet_name!r} on {rpc.display_url}")
    for label, d in zip(("receive", "change "), descriptors, strict=False):
        out(f"  {label}: {d}")
    if address := config.get("first_receive_address"):
        out(f"  receive address #0: {address}")
    out(f"secret stored in {settings.secrets_dir / cid}" if secret else f"credentials come from {args.cookie_file}")
    out(f"next: tally-server sync run {cid}, then link the wallet to a ledger account in the UI")
    return 0


def _run_with_progress(wallet: BitcoinRpc, fn, out) -> None:
    box: dict[str, BaseException] = {}

    def target():
        try:
            fn()
        except BaseException as e:  # re-raised on the main thread
            box["exc"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    rescanning = abandoned = False
    while t.is_alive():
        t.join(POLL_SECONDS)
        if t.is_alive():
            rescanning, abandoned = _report(wallet, out, rescanning, abandoned)
    if "exc" in box:
        raise box["exc"]


def _wait_for_rescan(wallet: BitcoinRpc, out) -> None:
    while (p := rescan_progress(wallet)) is not None:
        out(f"  rescanning … {p:.0%}")
        time.sleep(POLL_SECONDS)


def _report(wallet: BitcoinRpc, out, rescanning: bool, abandoned: bool) -> tuple[bool, bool]:
    """Report one poll. Returns whether a rescan has been seen, and whether our last getwalletinfo timed out.

    Only a percentage shows which step Core is on. A timed-out getwalletinfo keeps its Core RPC worker until the
    wallet lock frees, and on 28.1 a few of them stalled getrpcinfo too, so don't send another while one still waits.
    """
    activity = core_activity(wallet)
    seconds, waiting = activity or (None, False)
    if seconds is not None and not rescanning:
        out(f"  waiting on Bitcoin Core … {seconds:.0f}s")
    if abandoned and waiting:
        return rescanning, True
    try:
        # Without getrpcinfo a waiting call can't be seen, so keep the long timeout rather than pile up short ones.
        p = rescan_progress(wallet, timeout=PROBE_TIMEOUT) if activity else rescan_progress(wallet)
    except ConnectorError:
        return rescanning, True
    if p is None:
        return rescanning, False
    out(f"  rescanning … {p:.0%}")
    return True, False

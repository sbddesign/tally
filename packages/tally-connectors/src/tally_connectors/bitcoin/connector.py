"""Bitcoin on-chain wallet -> Snapshot, through the user's own Bitcoin Core node.

Tally never derives addresses or scans blocks. `tally-server bitcoin add` turns
the user's xpub(s) into descriptors and creates a watch-only descriptor wallet
in the node (`tally-<connector_id>`, one per connector, so any number of
on-chain wallets can coexist); Core rescans from the wallet birthday and keeps
the wallet current from then on. The connector only reads that wallet:
`listsinceblock` for the whole history and `getbalances` as a cross-check.

Every fetch is a full fetch (`window` is ignored; the sync engine's ext_id
index makes re-imports no-ops). A run refuses to return anything at all while
the node is still syncing, while the wallet is still rescanning, or when the
import never finished: a partial first sync would seed an opening balance that
double-counts the missing history once it appears. Past that point Core no longer
reports initial block download, yet its tip can still stop advancing: each account
carries the tip it was read at, and the server decides whether that tip is behind.

One wallet transaction becomes up to two journal transactions: `tx:<txid>` for
the amount that actually left or arrived, and `tx:<txid>:fee` for the miner
fee, so fees can be classified to an expense account without splitting
postings. A self-transfer or consolidation is fee-only. `include_change` is
passed to Core so sends whose outputs are all our own change still show up
(as send/receive pairs that net to zero) and their fee is not lost.

A wallet must hold exactly this connector's descriptors: `listsinceblock` and
`getbalances` cover the whole wallet, so any other descriptor in it (an earlier
key set under the same id, say) would mix its history into this feed. Both the
setup CLI and every fetch refuse such a wallet.

Reorg policy: an unconfirmed transaction is pending (never written) until it
has `min_confirmations` (default 1; 0 posts as soon as the node sees it). A
written transaction that later becomes
conflicted simply disappears from the snapshot; the append-only journal keeps
it and the next run flags the account for reconciliation with the delta.
"""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from decimal import Decimal
from typing import Any, ClassVar

from ..base import (
    Capability,
    ChainTip,
    ConnectorError,
    ConnectorWarning,
    DateWindow,
    ExternalAccount,
    ExternalTxn,
    Snapshot,
)
from ..registry import register
from .client import DEFAULT_RPC_URL, BitcoinRpc, RpcError, parse_auth
from .descriptors import canonical

ACCOUNT_ID = "wallet"
DEFAULT_MIN_CONFIRMATIONS = 1
INITIAL_RANGE = 999  # Core tops active ranged descriptors up by -keypool as it sees them used
PROBE_TIMEOUT = 30.0  # Progress polls. getwalletinfo answers as soon as the import frees the wallet lock
SETUP_HINT = "run `tally-server bitcoin add {id} …` on the server"


@register
class BitcoinConnector:
    kind: ClassVar[str] = "bitcoin"
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.TRANSACTIONS, Capability.BALANCES})
    setup: ClassVar[None] = None  # `tally-server bitcoin add`: the Core rescan blocks for hours, so not from a browser

    def __init__(self, connector_id: str, secret: str, config: dict | None = None, *, client: BitcoinRpc | None = None):
        self.connector_id = connector_id
        self.config = config or {}
        if not self.config.get("wallet"):
            raise ConnectorError(
                f"bitcoin connector {connector_id!r} is not set up; " + SETUP_HINT.format(id=connector_id)
            )
        if client is None:
            cookie = self.config.get("cookie_file")
            client = BitcoinRpc(
                str(self.config.get("rpc_url") or DEFAULT_RPC_URL),
                auth=None if cookie else parse_auth(secret),
                cookie_file=cookie,
            )
        self.client = client

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = dt.datetime.now(dt.UTC)
        today = now.date()
        before = self.client.requests
        errors: list[str] = []
        chain = self.client.call("getblockchaininfo")
        wallet = ensure_ready(self.client, self.config, chain=chain)
        expected, available = owned_balances(wallet.call("getbalances"))
        entries = wallet.call("listsinceblock", include_watchonly=True, include_change=True)["transactions"]
        txns, live_total = group_txns(entries, min_conf=min_confirmations(self.config), today=today)
        warnings = []
        if self.config.get("descriptors") and self.config.get("imported") and not entries and expected == 0:
            warnings.append(
                ConnectorWarning(
                    code="bitcoin_zero_history",
                    title="Bitcoin wallet history is empty",
                    message=(
                        "Bitcoin Core finished scanning this wallet but found no transactions or balance. "
                        "Check for a root-level key where account-level xpubs were expected, the wrong address type "
                        "(for example nested versus native SegWit), or a birthday after the first transaction. "
                        "Compare a receive address with the source wallet; set up a new feed with the correct "
                        "public descriptors (paste in the browser or use CLI: --descriptor) if needed."
                    ),
                    item_id=ACCOUNT_ID,
                    external_account_id=ACCOUNT_ID,
                )
            )
        # Every non-conflicted transaction, pending and immature included, is in Core's balance.
        if live_total != expected:
            errors.append(
                f"wallet {self.config['wallet']}: transactions sum to {live_total:.8f} BTC but Bitcoin Core reports "
                f"{expected:.8f} BTC; the history may be incomplete (was the rescan interrupted?)"
            )
        balance = sum((t.amount for t in txns if not t.pending), Decimal("0"))
        account = ExternalAccount(
            id=ACCOUNT_ID,
            institution="Bitcoin",
            name=str(self.config.get("name") or "On-chain wallet"),
            currency="BTC",
            balance=balance,
            balance_from_rows=True,
            available_balance=available,
            balance_date=today,
            transactions=[] if balances_only else txns,
            chain_tip=chain_tip(self.client, chain, now),
        )
        return Snapshot(
            connector_id=self.connector_id,
            fetched_at=now,
            window=window,
            accounts=[account],
            errors=errors,
            warnings=warnings,
            requests_used=self.client.requests - before,
        )


def min_confirmations(config: dict) -> int:
    """The configured threshold; 0 is a legitimate "post as soon as seen" choice, only None means default."""
    raw = config.get("min_confirmations")
    n = DEFAULT_MIN_CONFIRMATIONS if raw is None else int(raw)
    if n < 0:
        raise ConnectorError(f"min_confirmations must be 0 or more, not {n}")
    return n


def owned_balances(balances: dict) -> tuple[Decimal, Decimal]:
    """(everything the wallet owns, what is spendable now) across every bucket Core reports.

    Descriptor wallets put it all under `mine`; a legacy watch-only wallet (attached with
    --wallet) reports under `watchonly` instead; `avoid_reuse` wallets carve `used` out of
    `trusted`. listsinceblock covers all of them, so the cross-check must too.
    """
    total = available = Decimal("0")
    for section in ("mine", "watchonly"):
        b = balances.get(section) or {}
        trusted = _dec(b.get("trusted"))
        total += trusted + _dec(b.get("untrusted_pending")) + _dec(b.get("immature")) + _dec(b.get("used"))
        available += trusted
    return total, available


# ------------------------------------------------------------------ node state


def foreign_descriptors(wallet: BitcoinRpc, configured: list[str]) -> tuple[list[str], list[str]]:
    """(configured but absent, present but unconfigured) descriptors, in canonical form.

    A wallet holding descriptors this connector did not configure would mix their
    history into this feed: listsinceblock and getbalances cover the whole wallet.
    """
    wanted = {canonical(d) for d in configured}
    have = {canonical(d["desc"]) for d in wallet.call("listdescriptors").get("descriptors", [])}
    return sorted(wanted - have), sorted(have - wanted)


def chain_tip(rpc: BitcoinRpc, chain: dict, now: dt.datetime) -> ChainTip | None:
    """The node's tip as reported with this refresh. An unreadable tip time must not cost the refresh its balance.

    Older Core releases omit `time` from getblockchaininfo, so the tip's header answers instead.
    """
    height = chain.get("blocks")
    if not isinstance(height, int):
        return None
    block_time = chain.get("time")
    if block_time is None and chain.get("bestblockhash"):
        try:
            block_time = (rpc.call("getblockheader", blockhash=chain["bestblockhash"]) or {}).get("time")
        except ConnectorError:
            block_time = None
    headers = chain.get("headers")
    return ChainTip(
        chain=str(chain.get("chain") or ""),
        height=height,
        headers=headers if isinstance(headers, int) else height,
        block_time=dt.datetime.fromtimestamp(block_time, dt.UTC) if isinstance(block_time, int) else None,
        checked_at=now,
    )


def ensure_ready(rpc: BitcoinRpc, config: dict, *, chain: dict | None = None) -> BitcoinRpc:
    """Refuse unless the node is synced and the wallet is loaded, fully imported and not rescanning.

    Returns the wallet-scoped client. Shared by fetch and the setup CLI.
    """
    name = str(config["wallet"])
    chain = rpc.call("getblockchaininfo") if chain is None else chain
    if chain.get("initialblockdownload"):
        progress = float(chain.get("verificationprogress") or 0)
        raise ConnectorError(
            f"Bitcoin Core is still syncing the chain ({progress:.1%}); try again once it has caught up"
        )
    if name not in rpc.call("listwallets"):
        on_disk = {w.get("name") for w in rpc.call("listwalletdir").get("wallets", [])}
        if name not in on_disk:
            raise ConnectorError(f"wallet {name!r} does not exist in Bitcoin Core; " + SETUP_HINT.format(id="<id>"))
        rpc.call("loadwallet", filename=name)
    wallet = rpc.for_wallet(name)
    scanning = wallet.call("getwalletinfo").get("scanning")
    if scanning:
        progress = float(scanning.get("progress") or 0) if isinstance(scanning, dict) else 0.0
        raise ConnectorError(f"Bitcoin Core is still rescanning wallet {name} ({progress:.0%} done); try again later")
    configured = list(config.get("descriptors") or [])
    if configured:
        if not config.get("imported"):
            raise ConnectorError(
                f"wallet {name}: the descriptor import never finished; re-run `tally-server bitcoin add …` to resume"
            )
        missing, extra = foreign_descriptors(wallet, configured)
        if missing:
            raise ConnectorError(
                f"wallet {name} in Bitcoin Core does not hold this connector's descriptors ({missing[0][:40]}…); "
                "pick another connector id or remove that wallet"
            )
        if extra:
            raise ConnectorError(
                f"wallet {name} in Bitcoin Core also holds descriptors this connector never configured "
                f"({extra[0][:40]}…), whose history would be mixed into this feed; remove that wallet or pick "
                "another connector id"
            )
    return wallet


def rescan_progress(wallet: BitcoinRpc, **kw: Any) -> float | None:
    """Fraction done while Core is rescanning this wallet, else None."""
    scanning = wallet.call("getwalletinfo", **kw).get("scanning")
    if not scanning:
        return None
    return float(scanning.get("progress") or 0) if isinstance(scanning, dict) else 0.0


def core_activity(wallet: BitcoinRpc) -> tuple[float | None, bool] | None:
    """(seconds importdescriptors has run or None, whether any getwalletinfo is waiting), or None if Core won't say.

    getrpcinfo takes no wallet lock, so it answers while importdescriptors holds that lock. It runs for the whole
    call, rescan included, so this says Core is busy and not which step it is on. It does not name the wallet: with
    two imports the shorter time is the one that cannot overstate ours.
    """
    try:
        active = wallet.call("getrpcinfo", timeout=PROBE_TIMEOUT)["active_commands"]
        imports = [c["duration"] / 1e6 for c in active if c["method"] == "importdescriptors"]
        return (min(imports) if imports else None), any(c["method"] == "getwalletinfo" for c in active)
    except (ConnectorError, LookupError, TypeError):  # An rpcwhitelist can refuse it
        return None


def first_receive_address(rpc: BitcoinRpc, receive_descriptor: str) -> str | None:
    """Address #0 as the node derives it, for comparing with the source wallet. None if Core gives no single address."""
    try:
        addresses = rpc.call("deriveaddresses", descriptor=receive_descriptor, range=[0, 0])
    except RpcError:
        return None
    return addresses[0] if isinstance(addresses, list) and len(addresses) == 1 else None


def create_wallet(rpc: BitcoinRpc, name: str) -> None:
    rpc.call(
        "createwallet", wallet_name=name, disable_private_keys=True, blank=True, descriptors=True, load_on_startup=True
    )


def import_descriptors(wallet: BitcoinRpc, descriptors: list[str], birthday: dt.date | None) -> None:
    """Import (receive, change) and rescan from the birthday. Blocks for the whole rescan; idempotent.

    Re-importing a descriptor the wallet already holds (the resume path) must
    cover the range Core has since topped it up to, or Core rejects it.
    """
    ts = int(dt.datetime.combine(birthday, dt.time.min, tzinfo=dt.UTC).timestamp()) if birthday else 0
    existing = {
        canonical(d["desc"]): int((d.get("range") or [0, 0])[1])
        for d in wallet.call("listdescriptors").get("descriptors", [])
    }
    requests = [
        {
            "desc": d,
            "active": True,
            "internal": i == 1,
            "range": [0, max(INITIAL_RANGE, existing.get(canonical(d), 0))],
            "timestamp": ts,
        }
        for i, d in enumerate(descriptors)
    ]
    results = wallet.call("importdescriptors", requests=requests, timeout=None)
    failed = [r for r in results if not r.get("success")]
    if failed:
        err = (failed[0].get("error") or {}).get("message", "unknown error")
        if "prune" in err.lower():
            raise ConnectorError(
                "the wallet birthday is older than this pruned node's history; use an unpruned node or a later "
                "birthday (older history then lands in the opening balance)"
            )
        raise ConnectorError(f"Bitcoin Core could not import the descriptors: {err}")


# ------------------------------------------------------------- transactions


def group_txns(entries: list[dict[str, Any]], *, min_conf: int, today: dt.date) -> tuple[list[ExternalTxn], Decimal]:
    """listsinceblock entries -> journal-shaped transactions, plus the wallet's live total for cross-checking.

    Core lists one entry per (txid, address, category). Summing the amounts of a
    txid's entries (change included) gives what left or arrived, excluding the
    fee, which Core repeats on every send entry and is counted once.
    """
    groups: dict[str, list[dict]] = defaultdict(list)
    for e in entries:
        groups[str(e.get("txid"))].append(e)
    out: list[ExternalTxn] = []
    live_total = Decimal("0")
    for txid, group in groups.items():
        first = group[0]
        confs = int(first.get("confirmations") or 0)
        categories = {str(e.get("category")) for e in group}
        if confs < 0 or any(e.get("abandoned") for e in group) or "orphan" in categories:
            continue  # conflicted / abandoned / reorged-away coinbase: not part of the wallet's history
        net = sum((_dec(e.get("amount")) for e in group), Decimal("0"))
        fee = next((_dec(e["fee"]) for e in group if e.get("fee") is not None), Decimal("0"))
        live_total += net + fee
        coinbase = "immature" in categories or "generate" in categories
        final = confs >= min_conf and "immature" not in categories
        seen = dt.datetime.fromtimestamp(int(first.get("time") or 0), dt.UTC).date()
        mined = dt.datetime.fromtimestamp(int(first.get("blocktime") or 0), dt.UTC).date() if confs > 0 else seen
        posted = min(mined, today)  # a block time can run ahead of the clock; never post after balance_date
        memo = "; ".join(_memo_bits(txid, group, net))
        if net != 0:
            title = "Coinbase reward" if coinbase else ("Received bitcoin" if net > 0 else "Sent bitcoin")
            out.append(
                ExternalTxn(
                    id=f"tx:{txid}",
                    posted=posted,
                    amount=net,
                    payee=title,
                    memo=memo,
                    pending=not final,
                    transacted_at=seen,
                )
            )
        if fee != 0:
            out.append(
                ExternalTxn(
                    id=f"tx:{txid}:fee",
                    posted=posted,
                    amount=fee,
                    payee="Network fee" if net != 0 else "Network fee (consolidation)",
                    memo=memo,
                    pending=not final,
                    transacted_at=seen,
                )
            )
    out.sort(key=lambda t: (t.posted, t.id))
    return out, live_total


def _memo_bits(txid: str, group: list[dict], net: Decimal) -> list[str]:
    bits = [f"txid {txid}"]
    ours = {str(e.get("address")) for e in group if e.get("category") in ("receive", "immature", "generate")}
    if net < 0:
        external = [
            str(e.get("address")) for e in group if e.get("category") == "send" and str(e.get("address")) not in ours
        ]
        external = list(dict.fromkeys(a for a in external if a and a != "None"))
        if external:
            bits.append(f"to {external[0]}" + (f" (+{len(external) - 1} more)" if len(external) > 1 else ""))
    elif net > 0:
        addrs = [a for a in dict.fromkeys(ours) if a and a != "None"]
        if addrs:
            bits.append(f"at {addrs[0]}" + (f" (+{len(addrs) - 1} more)" if len(addrs) > 1 else ""))
    labels = [str(e.get("label")) for e in group if e.get("label")]
    if labels:
        bits.append(f"label {labels[0]}")
    return bits


def _dec(v: Any) -> Decimal:
    if v is None or v == "":
        return Decimal("0")
    return v if isinstance(v, Decimal) else Decimal(str(v))

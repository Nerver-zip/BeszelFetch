"""Materialize reactive 24h traffic total globals and seed initial clip values."""
import json


def seed_chunks(payload):
    """Integrate 6 chunks of 12 twenty-minute intervals, returned in MiB."""
    chunks = [[0.0] * 6, [0.0] * 6]
    items = payload.get("items", [])[:72]
    for idx, item in enumerate(items):
        chunk = idx // 12
        try:
            stats = item.get("stats") or {}
            b = stats.get("b")
            if isinstance(b, list) and len(b) >= 2:
                tx_rate = float(b[0])
                rx_rate = float(b[1])
            else:
                tx_rate = float(stats.get("ns", 0)) * 1048576
                rx_rate = float(stats.get("nr", 0)) * 1048576
            chunks[0][chunk] += max(0.0, tx_rate) * 1200 / 1048576
            chunks[1][chunk] += max(0.0, rx_rate) * 1200 / 1048576
        except (KeyError, ValueError, TypeError, IndexError):
            continue
    return chunks


def seed_totals(payload, now=None):
    """Integrate 24h byte totals directly across available 20m interval records, returned in MiB."""
    tx_chunks, rx_chunks = seed_chunks(payload)
    return [sum(tx_chunks), sum(rx_chunks)]


def make_chunk_expr(start, count, direction_idx, legacy_field):
    # Scale each B/s sample to KiB/s first (/ 1024), sum the 12-item chunk, then
    # convert to MiB (* 1200 / 1024 = * 1.171875 exact) and round to plain decimal.
    # Avoids 32-bit int overflow (> 2 GiB) AND Java E-4 scientific notation (< 1 KiB/s).
    b_parts = "+".join(
        f'((tc(json, gv(day_json), ".items[{i}].stats.b[{direction_idx}]") + 0) / 1024)'
        for i in range(start, start + count)
    )
    legacy_parts = "+".join(
        f'(tc(json, gv(day_json), ".items[{i}].stats.{legacy_field}") + 0)'
        for i in range(start, start + count)
    )
    return (
        f'if(tc(json, gv(day_json), ".items[0].stats.b[0]") != "", '
        f'mu(round, ({b_parts}) * 1.171875, 4), '
        f'mu(round, ({legacy_parts}) * 1200, 4))'
    )


def add_daily_actions(globals_, evaluate=None, store=None):
    raw_history = globals_.get("day_json", {}).get("value", "{}")
    try:
        history_data = json.loads(raw_history)
    except Exception:
        history_data = {}
    tx_chunks, rx_chunks = seed_chunks(history_data)
    tx, rx = sum(tx_chunks), sum(rx_chunks)

    # Materialize 6 chunks of 12 items (72 items = 24h of 20m intervals) inside
    # the refresh/history Flow so UI formulas (day_rx/day_tx) read plain TEXT
    # numbers in O(1) without re-parsing day_json hundreds of times per render.
    actions = []
    for i in range(6):
        rx_expr = make_chunk_expr(i * 12, 12, 1, "nr")
        tx_expr = make_chunk_expr(i * 12, 12, 0, "ns")
        globals_[f"drx{i}"] = {
            "index": len(globals_), "type": "TEXT", "title": f"drx{i}",
            "value": str(round(rx_chunks[i], 4)) if rx_chunks[i] > 0 else "0",
        }
        globals_[f"dtx{i}"] = {
            "index": len(globals_), "type": "TEXT", "title": f"dtx{i}",
            "value": str(round(tx_chunks[i], 4)) if tx_chunks[i] > 0 else "0",
        }
        if evaluate is not None and store is not None:
            actions += [
                evaluate(f'if(gv(day_ok) = 1, {rx_expr}, gv(drx{i}))'),
                store(f"drx{i}"),
                evaluate(f'if(gv(day_ok) = 1, {tx_expr}, gv(dtx{i}))'),
                store(f"dtx{i}"),
            ]

    rx_sum = " + ".join(f"gv(drx{i})" for i in range(6))
    tx_sum = " + ".join(f"gv(dtx{i})" for i in range(6))

    globals_["net_24h_rx"] = {
        "index": len(globals_), "type": "TEXT", "title": "net_24h_rx",
        "value": str(round(rx, 2)) if rx > 0 else "0",
    }
    globals_["net_24h_tx"] = {
        "index": len(globals_), "type": "TEXT", "title": "net_24h_tx",
        "value": str(round(tx, 2)) if tx > 0 else "0",
    }
    if evaluate is not None and store is not None:
        actions += [
            evaluate(f'if(gv(day_ok) = 1, mu(round, {rx_sum}, 2), gv(net_24h_rx))'),
            store("net_24h_rx"),
            evaluate(f'if(gv(day_ok) = 1, mu(round, {tx_sum}, 2), gv(net_24h_tx))'),
            store("net_24h_tx"),
        ]
    return actions

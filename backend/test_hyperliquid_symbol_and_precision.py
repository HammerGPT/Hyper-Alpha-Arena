"""Offline regression tests for Hyperliquid mixed-case k-prefixed perps and tick/sigfig rounding."""

from decimal import Decimal
from types import SimpleNamespace
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


def _ensure_offline_backend_imports() -> None:
    if "backend" not in [p.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for p in sys.path]:
        import pathlib

        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

    if "database.connection" not in sys.modules:
        from sqlalchemy import create_engine
        from sqlalchemy.orm import declarative_base, sessionmaker

        conn_mod = types.ModuleType("database.connection")
        engine = create_engine("sqlite:///:memory:")
        conn_mod.engine = engine
        conn_mod.SessionLocal = sessionmaker(bind=engine)
        conn_mod.Base = declarative_base()
        conn_mod.get_db = lambda: iter([conn_mod.SessionLocal()])
        sys.modules["database.connection"] = conn_mod


_ensure_offline_backend_imports()

from services.exchanges.symbol_mapper import SymbolMapper  # noqa: E402
from services.hyperliquid_symbol_service import _restore_hip3_mappings  # noqa: E402
from services.hyperliquid_trading_client import HyperliquidTradingClient  # noqa: E402


def _make_bare_client(name_to_coin=None, coin_to_asset=None, asset_to_sz=None) -> HyperliquidTradingClient:
    client = HyperliquidTradingClient.__new__(HyperliquidTradingClient)
    client.environment = "mainnet"
    client.api_url = "https://api.hyperliquid.xyz"
    client.hip3_sdk_enabled = False
    client.sdk_info = SimpleNamespace(
        name_to_coin=name_to_coin or {},
        coin_to_asset=coin_to_asset or {},
        asset_to_sz_decimals=asset_to_sz or {},
    )
    return client


def test_symbol_mapper_round_trips_mixed_case_hyperliquid_k_perps() -> None:
    SymbolMapper.clear_hip3_mappings()
    SymbolMapper.clear_hyperliquid_mappings()

    for internal, native in [
        ("KPEPE", "kPEPE"),
        ("KSHIB", "kSHIB"),
        ("KBONK", "kBONK"),
        ("KFLOKI", "kFLOKI"),
        ("KLUNC", "kLUNC"),
        ("KNEIRO", "kNEIRO"),
        ("KDOGS", "kDOGS"),
    ]:
        assert SymbolMapper.to_exchange(internal, "hyperliquid") == native
        assert SymbolMapper.to_exchange(native, "hyperliquid") == native
        assert SymbolMapper.to_exchange(native.lower(), "hyperliquid") == native
        assert SymbolMapper.to_internal(native, "hyperliquid") == internal

    assert SymbolMapper.to_exchange("BTC", "hyperliquid") == "BTC"
    assert SymbolMapper.to_internal("BTC", "hyperliquid") == "BTC"


def test_restore_mappings_registers_dynamic_mixed_case_hyperliquid_coins() -> None:
    SymbolMapper.clear_hip3_mappings()
    SymbolMapper.clear_hyperliquid_mappings()

    _restore_hip3_mappings(
        [
            {"symbol": "KMOG", "name": "kMOG", "type": "perp"},
            {"symbol": "GOLD", "name": "xyz:GOLD", "type": "hip3"},
        ]
    )
    assert SymbolMapper.to_exchange("KMOG", "hyperliquid") == "kMOG"
    assert SymbolMapper.to_internal("kMOG", "hyperliquid") == "KMOG"
    assert SymbolMapper.to_exchange("GOLD", "hyperliquid") == "xyz:GOLD"
    assert SymbolMapper.to_internal("xyz:GOLD", "hyperliquid") == "GOLD"


def test_trading_client_resolves_mixed_case_symbol_and_precision_offline() -> None:
    SymbolMapper.clear_hyperliquid_mappings()
    client = _make_bare_client(
        name_to_coin={"kPEPE": "kPEPE", "BTC": "BTC"},
        coin_to_asset={"kPEPE": 15, "BTC": 0},
        asset_to_sz={15: 0, 0: 5},
    )
    assert client._get_exchange_symbol("KPEPE") == "kPEPE"

    meta_resp = MagicMock()
    meta_resp.json.return_value = {"universe": [{"name": "kPEPE", "szDecimals": 0}]}
    meta_resp.raise_for_status.return_value = None

    l2_resp = MagicMock()
    l2_resp.json.return_value = {
        "levels": [
            [{"px": "0.006363", "sz": "500000"}],
            [{"px": "0.006364", "sz": "500000"}],
        ]
    }
    l2_resp.raise_for_status.return_value = None

    with patch("services.hyperliquid_trading_client.requests.post", side_effect=[meta_resp, l2_resp]) as mock_post:
        prec = client._get_asset_precision("KPEPE")

    assert mock_post.call_args_list[1].kwargs["json"] == {"type": "l2Book", "coin": "kPEPE"}
    assert prec["size_decimals"] == 0
    assert prec["size_step"] == Decimal("1")
    assert prec["price_tick"] == Decimal("0.000001")
    assert prec["price_decimals"] == 6


def test_hyperliquid_price_rounding_respects_six_digit_integers_and_five_sigfigs() -> None:
    client = _make_bare_client()

    # 1. BTC >= $100,000 allows 1-dollar integer ticks (not $10 multiples)
    btc_px = client._round_to_precision(
        105432.6,
        price_decimals=0,
        size_decimals=5,
        is_price=True,
        price_tick=Decimal("1"),
        is_buy=True,
    )
    assert btc_px == pytest.approx(105433.0)

    # 2. Aggressive IOC order on 5-digit price never overflows to 6 non-integer sigfigs
    btc_ioc = client._round_to_precision(
        48644.0,
        price_decimals=1,
        size_decimals=5,
        is_price=True,
        price_tick=Decimal("0.1"),
        is_buy=True,
        force_aggressive=True,
    )
    assert btc_ioc == float(int(btc_ioc))

    # 3. Crossing from <$100 (0.001 tick) to >=$100 enforces 0.01 5-sigfig tick
    sol_tp = client._round_to_precision(
        105.111,
        price_decimals=3,
        size_decimals=2,
        is_price=True,
        price_tick=Decimal("0.001"),
        is_buy=False,
    )
    assert sol_tp == pytest.approx(105.11)

"""Unit tests for optional POLYMARKET_BUILDER_CODE attribution in polymarket.execution.wallet."""
import logging
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from polymarket.execution import wallet


_VALID_HEX = "A1b2C3d4" * 8
_VALID_LOWER = f"0x{_VALID_HEX.lower()}"
_DUMMY_PK = "0x" + ("11" * 32)
_DUMMY_PROXY = "0x" + ("22" * 20)


class _FakeBuilderConfig:
    def __init__(self, builder_address: str = "", builder_code: str = ""):
        self.builder_address = builder_address
        self.builder_code = builder_code


class _FakeSignatureTypeV2:
    EOA = 0
    POLY_PROXY = 1
    POLY_GNOSIS_SAFE = 2
    POLY_1271 = 3


@pytest.fixture(autouse=True)
def _reset_wallet_singleton(monkeypatch):
    wallet._client = None
    monkeypatch.setenv("POLYGON_PRIVATE_KEY", _DUMMY_PK)
    monkeypatch.delenv("CLOB_API_KEY", raising=False)
    monkeypatch.delenv("CLOB_SECRET", raising=False)
    monkeypatch.delenv("CLOB_PASS_PHRASE", raising=False)
    monkeypatch.delenv("POLY_PROXY_ADDRESS", raising=False)
    monkeypatch.delenv("POLY_ADDRESS", raising=False)
    monkeypatch.delenv("POLYMARKET_BUILDER_CODE", raising=False)
    yield
    wallet._client = None


def _install_fake_clob(monkeypatch, client_cls):
    pkg = types.ModuleType("py_clob_client_v2")
    clob_types = types.ModuleType("py_clob_client_v2.clob_types")
    order_builder = types.ModuleType("py_clob_client_v2.order_builder")
    ob_builder = types.ModuleType("py_clob_client_v2.order_builder.builder")

    pkg.ClobClient = client_cls
    pkg.ApiCreds = lambda **kw: SimpleNamespace(**kw)
    pkg.clob_types = clob_types
    pkg.order_builder = order_builder
    clob_types.BuilderConfig = _FakeBuilderConfig
    ob_builder.SignatureTypeV2 = _FakeSignatureTypeV2
    order_builder.builder = ob_builder

    monkeypatch.setitem(sys.modules, "py_clob_client_v2", pkg)
    monkeypatch.setitem(sys.modules, "py_clob_client_v2.clob_types", clob_types)
    monkeypatch.setitem(sys.modules, "py_clob_client_v2.order_builder", order_builder)
    monkeypatch.setitem(sys.modules, "py_clob_client_v2.order_builder.builder", ob_builder)


def _make_mock_client_cls():
    l1_instance = MagicMock()
    l1_instance.create_or_derive_api_key.return_value = SimpleNamespace(api_key="derived-key-123")
    l2_instance = MagicMock()
    mock_cls = MagicMock(side_effect=[l1_instance, l2_instance])
    return mock_cls, l1_instance, l2_instance


class TestOptionalBuilderCode:
    @pytest.mark.parametrize("raw_val", [None, "", "   \t\n  "])
    def test_unset_or_blank_omits_builder_config(self, monkeypatch, raw_val):
        if raw_val is None:
            monkeypatch.delenv("POLYMARKET_BUILDER_CODE", raising=False)
        else:
            monkeypatch.setenv("POLYMARKET_BUILDER_CODE", raw_val)

        mock_cls, _, l2_instance = _make_mock_client_cls()
        _install_fake_clob(monkeypatch, mock_cls)
        res = wallet.get_clob_client()

        assert res is l2_instance
        assert len(mock_cls.call_args_list) == 2
        for call in mock_cls.call_args_list:
            assert "builder_config" not in call.kwargs

    @pytest.mark.parametrize("with_proxy", [True, False])
    @pytest.mark.parametrize("raw_val", [f"  0X{_VALID_HEX} ", f"  {_VALID_HEX} "])
    def test_valid_builder_code_attaches_only_to_l2_client(
        self, monkeypatch, with_proxy, raw_val
    ):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", raw_val)
        if with_proxy:
            monkeypatch.setenv("POLY_PROXY_ADDRESS", _DUMMY_PROXY)

        mock_cls, _, l2_instance = _make_mock_client_cls()
        _install_fake_clob(monkeypatch, mock_cls)
        res = wallet.get_clob_client()

        assert res is l2_instance
        l1_call, l2_call = mock_cls.call_args_list
        assert "builder_config" not in l1_call.kwargs
        assert "builder_config" in l2_call.kwargs
        assert l2_call.kwargs["builder_config"].builder_code == _VALID_LOWER
        if with_proxy:
            assert l2_call.kwargs["funder"] == _DUMMY_PROXY
        else:
            assert "funder" not in l2_call.kwargs

    @pytest.mark.parametrize(
        "bad_val",
        [
            "not-hex",
            "0x1234",
            "0x" + ("ab" * 33),
            "0x" + ("0" * 64),
            "0" * 64,
        ],
    )
    def test_invalid_or_zero_builder_code_warns_and_is_ignored(
        self, monkeypatch, caplog, bad_val
    ):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", bad_val)
        mock_cls, _, l2_instance = _make_mock_client_cls()
        _install_fake_clob(monkeypatch, mock_cls)

        with caplog.at_level(logging.WARNING, logger=wallet.log.name):
            res = wallet.get_clob_client()

        assert res is l2_instance
        l1_call, l2_call = mock_cls.call_args_list
        assert "builder_config" not in l1_call.kwargs
        assert "builder_config" not in l2_call.kwargs
        assert any("POLYMARKET_BUILDER_CODE" in rec.message for rec in caplog.records)

    def test_incompatible_client_signature_warns_and_skips_builder_config(
        self, monkeypatch, caplog
    ):
        monkeypatch.setenv("POLYMARKET_BUILDER_CODE", _VALID_LOWER)
        instances = []

        class LegacyClobClient:
            def __init__(self, host, chain_id, key=None, creds=None, signature_type=None, funder=None):
                self.creds = creds
                instances.append(self)

            def create_or_derive_api_key(self):
                return SimpleNamespace(api_key="derived-key-123")

        _install_fake_clob(monkeypatch, LegacyClobClient)
        with caplog.at_level(logging.WARNING, logger=wallet.log.name):
            res = wallet.get_clob_client()

        assert isinstance(res, LegacyClobClient)
        assert len(instances) == 2
        assert instances[0].creds is None
        assert instances[1].creds is not None
        assert any("builder_config" in rec.message for rec in caplog.records)

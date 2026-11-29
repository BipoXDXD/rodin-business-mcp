"""Unit tests for environment-based Keychain configuration and Codex/Claude Code wiring."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rodin_business_mcp.app import create_server
from rodin_business_mcp.config import (
    KEYCHAIN_API_SERVICE,
    KEYCHAIN_OAUTH_SERVICE,
    ApiKeyProvider,
    ServerConfig,
    env_flag,
)


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in {
            "RODIN_API_KEY",
            "RODIN_KEYCHAIN_SERVICE",
            "RODIN_KEYCHAIN_OAUTH_SERVICE",
            "RODIN_KEYCHAIN_ONLY",
        }
    }
    env.update(overrides)
    return env


class ConfigEnvTests(unittest.TestCase):
    def test_defaults_preserved_when_env_vars_unset_or_blank(self):
        with patch.dict(os.environ, _clean_env(), clear=True):
            bundle = create_server()
            self.assertEqual(bundle.config.keychain_api_service, KEYCHAIN_API_SERVICE)
            self.assertEqual(bundle.config.keychain_oauth_service, KEYCHAIN_OAUTH_SERVICE)
            self.assertEqual(bundle.key_provider.service, KEYCHAIN_API_SERVICE)
            self.assertFalse(bundle.key_provider.keychain_only)
            self.assertEqual(bundle.oauth_bridge.store._service, KEYCHAIN_OAUTH_SERVICE)

        with patch.dict(
            os.environ,
            _clean_env(
                RODIN_KEYCHAIN_SERVICE="   ",
                RODIN_KEYCHAIN_OAUTH_SERVICE="  ",
                RODIN_KEYCHAIN_ONLY="0",
            ),
            clear=True,
        ):
            bundle = create_server()
            self.assertEqual(bundle.config.keychain_api_service, KEYCHAIN_API_SERVICE)
            self.assertEqual(bundle.config.keychain_oauth_service, KEYCHAIN_OAUTH_SERVICE)
            self.assertFalse(bundle.key_provider.keychain_only)

    def test_custom_keychain_services_from_env(self):
        with patch.dict(
            os.environ,
            _clean_env(
                RODIN_KEYCHAIN_SERVICE="  hyper3d-business-key  ",
                RODIN_KEYCHAIN_OAUTH_SERVICE="  hyper3d-oauth-custom  ",
            ),
            clear=True,
        ):
            bundle = create_server()
            self.assertEqual(bundle.config.keychain_api_service, "hyper3d-business-key")
            self.assertEqual(bundle.config.keychain_oauth_service, "hyper3d-oauth-custom")
            self.assertEqual(bundle.key_provider.service, "hyper3d-business-key")
            self.assertEqual(bundle.oauth_bridge.store._service, "hyper3d-oauth-custom")

    def test_explicit_config_and_key_provider_override_env(self):
        with patch.dict(
            os.environ,
            _clean_env(
                RODIN_KEYCHAIN_SERVICE="env-service",
                RODIN_KEYCHAIN_OAUTH_SERVICE="env-oauth",
                RODIN_KEYCHAIN_ONLY="1",
            ),
            clear=True,
        ):
            explicit_cfg = ServerConfig(
                keychain_api_service="explicit-service",
                keychain_oauth_service="explicit-oauth",
            )
            explicit_keys = ApiKeyProvider(service="explicit-key-service", keychain_only=False)
            bundle = create_server(config=explicit_cfg, key_provider=explicit_keys)
            self.assertEqual(bundle.config.keychain_api_service, "explicit-service")
            self.assertEqual(bundle.config.keychain_oauth_service, "explicit-oauth")
            self.assertIs(bundle.key_provider, explicit_keys)
            self.assertFalse(bundle.key_provider.keychain_only)

    def test_keychain_only_truthy_values_and_falsey_values(self):
        for raw in ("1", "true", "TRUE", " yes ", "Yes"):
            with self.subTest(raw=raw), patch.dict(
                os.environ, _clean_env(RODIN_KEYCHAIN_ONLY=raw), clear=True
            ):
                self.assertTrue(env_flag("RODIN_KEYCHAIN_ONLY"))
                bundle = create_server()
                self.assertTrue(bundle.key_provider.keychain_only)

        for raw in ("", "0", "false", "no", "off", "random"):
            with self.subTest(raw=raw), patch.dict(
                os.environ, _clean_env(RODIN_KEYCHAIN_ONLY=raw), clear=True
            ):
                self.assertFalse(env_flag("RODIN_KEYCHAIN_ONLY"))
                bundle = create_server()
                self.assertFalse(bundle.key_provider.keychain_only)

    def test_keychain_only_ignores_rodin_api_key_and_reads_configured_service(self):
        seen_cmds: list[list[str]] = []

        def fake_runner(cmd, **kwargs):
            seen_cmds.append(list(cmd))
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout="KEYCHAIN-SECRET-VALUE\n", stderr=""
            )

        with patch.dict(
            os.environ,
            _clean_env(
                RODIN_API_KEY="ENV-SHOULD-BE-IGNORED",
                RODIN_KEYCHAIN_SERVICE="hyper3d-business-key",
                RODIN_KEYCHAIN_ONLY="1",
            ),
            clear=True,
        ), patch.object(ApiKeyProvider, "_has_keychain", return_value=True):
            bundle = create_server()
            bundle.key_provider._runner = fake_runner
            token = bundle.key_provider.get()
            self.assertEqual(token, "KEYCHAIN-SECRET-VALUE")
            self.assertEqual(
                seen_cmds,
                [["/usr/bin/security", "find-generic-password", "-s", "hyper3d-business-key", "-w"]],
            )

    def test_keychain_only_raises_even_when_rodin_api_key_is_set_if_keychain_missing(self):
        def failing_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(args=cmd, returncode=44, stdout="", stderr="not found")

        with patch.dict(
            os.environ,
            _clean_env(
                RODIN_API_KEY="ENV-SHOULD-BE-IGNORED",
                RODIN_KEYCHAIN_SERVICE="hyper3d-business-key",
                RODIN_KEYCHAIN_ONLY="true",
            ),
            clear=True,
        ), patch.object(ApiKeyProvider, "_has_keychain", return_value=True):
            bundle = create_server()
            bundle.key_provider._runner = failing_runner
            with self.assertRaises(RuntimeError) as ctx:
                bundle.key_provider.get()
            self.assertIn("hyper3d-business-key", str(ctx.exception))
            self.assertIn("RODIN_KEYCHAIN_ONLY", str(ctx.exception))
            self.assertNotIn("ENV-SHOULD-BE-IGNORED", str(ctx.exception))
            self.assertFalse(bundle.key_provider.is_configured())

    def test_default_mode_prefers_rodin_api_key_over_keychain(self):
        called = False

        def unexpected_runner(cmd, **kwargs):
            nonlocal called
            called = True
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="KEYCHAIN", stderr="")

        with patch.dict(
            os.environ,
            _clean_env(RODIN_API_KEY="ENV-API-KEY-VALUE"),
            clear=True,
        ):
            provider = ApiKeyProvider(keychain_runner=unexpected_runner)
            self.assertEqual(provider.get(), "ENV-API-KEY-VALUE")
            self.assertFalse(called)


if __name__ == "__main__":
    unittest.main()

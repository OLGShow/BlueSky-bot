from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

APP_DIR = Path(__file__).resolve().parents[1] / "app"
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))


def _install_import_stubs() -> None:
    if "atproto" not in sys.modules:
        atproto = types.ModuleType("atproto")
        atproto.AsyncClient = mock.MagicMock
        atproto.models = types.ModuleType("atproto.models")
        sys.modules["atproto"] = atproto
        sys.modules["atproto.models"] = atproto.models
    models = sys.modules["atproto"].models
    if not hasattr(models, "ComAtprotoRepoStrongRef"):
        models.ComAtprotoRepoStrongRef = SimpleNamespace(
            Main=lambda **kwargs: SimpleNamespace(**kwargs)
        )
    if not hasattr(models, "AppBskyFeedPost"):
        models.AppBskyFeedPost = SimpleNamespace(
            ReplyRef=lambda **kwargs: SimpleNamespace(**kwargs)
        )
    if "emoji" not in sys.modules:
        sys.modules["emoji"] = types.ModuleType("emoji")


_install_import_stubs()

from auth_service import AuthService  # noqa: E402
from bluesky_bot_v2 import AutonomousBlueskyBotV2  # noqa: E402


def _bot(public_client: SimpleNamespace) -> tuple[AutonomousBlueskyBotV2, mock.AsyncMock]:
    bot = AutonomousBlueskyBotV2.__new__(AutonomousBlueskyBotV2)
    bot.handle = "bot.bsky.social"
    bot.password = "app-password"
    login = mock.AsyncMock(return_value=None)
    refresh_session = mock.AsyncMock(return_value=SimpleNamespace())
    bot.bluesky_client = SimpleNamespace(
        login=login,
        export_session_string=lambda: "session",
        me=None,
        com=SimpleNamespace(
            atproto=SimpleNamespace(
                server=SimpleNamespace(refresh_session=refresh_session)
            )
        ),
    )
    bot.session_store = SimpleNamespace(
        load=lambda: None,
        clear=lambda: None,
        save=lambda _session: None,
    )

    async def execute(fn, *args, **kwargs):
        return await fn(*args, **kwargs)

    bot._atproto_execute = execute
    bot.public_bluesky_client = public_client
    bot._auth_ports_for_test = bot._build_auth_ports()
    return bot, login


def _public_client(profile: SimpleNamespace) -> tuple[SimpleNamespace, mock.AsyncMock]:
    get_profile = mock.AsyncMock(return_value=profile)
    client = SimpleNamespace(
        app=SimpleNamespace(
            bsky=SimpleNamespace(
                actor=SimpleNamespace(get_profile=get_profile)
            )
        )
    )
    return client, get_profile


def test_credential_login_fetches_profile_from_public_api() -> None:
    profile = SimpleNamespace(did="did:plc:test", handle="bot.bsky.social")
    public_client, get_profile = _public_client(profile)
    bot, login = _bot(public_client)

    result = asyncio.run(bot._auth_ports_for_test.credential_login())

    assert result is profile
    assert bot.bluesky_client.me is profile
    login.assert_awaited_once_with(
        "bot.bsky.social", "app-password", fetch_bsky_profile=False
    )
    get_profile.assert_awaited_once_with(params={"actor": "bot.bsky.social"})
    bot.bluesky_client.com.atproto.server.refresh_session.assert_not_awaited()


def test_restore_login_refreshes_session_before_accepting_it() -> None:
    profile = SimpleNamespace(did="did:plc:test", handle="bot.bsky.social")
    public_client, get_profile = _public_client(profile)
    bot, login = _bot(public_client)

    result = asyncio.run(bot._auth_ports_for_test.restore_login("saved-session"))

    assert result is profile
    assert bot.bluesky_client.me is profile
    login.assert_awaited_once_with(
        session_string="saved-session", fetch_bsky_profile=False
    )
    get_profile.assert_awaited_once_with(params={"actor": "bot.bsky.social"})
    bot.bluesky_client.com.atproto.server.refresh_session.assert_awaited_once_with()


def test_revoked_restored_session_falls_back_to_credential_login() -> None:
    profile = SimpleNamespace(did="did:plc:test", handle="bot.bsky.social")
    public_client, _get_profile = _public_client(profile)
    bot, login = _bot(public_client)
    bot._auth_ports_for_test.ensure_http = mock.AsyncMock()
    bot.authenticated = False
    bot._auth_ports_for_test.load_session = lambda: "saved-session"
    bot._auth_ports_for_test.clear_session = mock.Mock()
    bot.bluesky_client.com.atproto.server.refresh_session.side_effect = RuntimeError(
        "400 ExpiredToken: Token has been revoked"
    )

    with mock.patch("auth_service.record_incident"):
        result = asyncio.run(AuthService(bot._auth_ports_for_test).authenticate())

    assert result is True
    assert bot.authenticated is True
    bot._auth_ports_for_test.clear_session.assert_called_once_with()
    assert login.await_args_list == [
        mock.call(session_string="saved-session", fetch_bsky_profile=False),
        mock.call("bot.bsky.social", "app-password", fetch_bsky_profile=False),
    ]


def test_follow_candidate_profile_uses_public_api() -> None:
    profile = SimpleNamespace(did="did:plc:candidate", handle="candidate.bsky.social")
    public_client, get_profile = _public_client(profile)
    bot, _login = _bot(public_client)
    authenticated_get_profile = mock.AsyncMock()
    bot.bluesky_client.app = SimpleNamespace(
        bsky=SimpleNamespace(
            actor=SimpleNamespace(get_profile=authenticated_get_profile)
        )
    )
    bot.engagement_service = SimpleNamespace(follow=mock.AsyncMock())
    bot.update_user_relationship = mock.MagicMock()
    bot.followed_users = set()
    bot.memory = SimpleNamespace(user_relationships={})

    ports = bot._build_follow_ports()
    result = asyncio.run(ports.get_profile("did:plc:candidate"))

    assert result is profile
    get_profile.assert_awaited_once_with(params={"actor": "did:plc:candidate"})
    authenticated_get_profile.assert_not_awaited()

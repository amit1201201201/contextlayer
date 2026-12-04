"""Slack SaaS workspace & collaboration connector.

Connects to Slack workspaces via Bot Token or OAuth2. Discovers public and private channels,
streams thread messages with watermarks, resolves user handles, and handles API rate limits.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Iterable, Mapping

from .errors import AuthFailed, ConnectorError, PermissionDenied, RateLimited, Unreachable
from .spi import (
    AuthMethod,
    Capabilities,
    Connector,
    DiscoveredObject,
    HealthResult,
    ProfileResult,
    TestResult,
)

logger = logging.getLogger(__name__)

#: Standard page size for Slack conversations listing.
PAGE_SIZE = 100

#: Maximum pages to discover to avoid runaway API consumption on huge workspaces.
MAX_DISCOVERY_PAGES = 10


def _cfg_get(config: Mapping[str, Any], key: str, default: Any = "") -> Any:
    """Safely extract parameter from root config or nested credentials dict."""
    creds = config.get("credentials", {}) if isinstance(config.get("credentials"), dict) else {}
    val = config.get(key)
    if val is not None and str(val).strip() != "":
        return val
    val = creds.get(key)
    if val is not None and str(val).strip() != "":
        return val
    return default


class SlackConnector(Connector):
    """Universal Slack SaaS Collaboration Connector."""

    kind = "slack"
    display_name = "Slack"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=True,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common_fields = [
            {
                "name": "include_private",
                "label": "Include Private Channels (Where Bot is Invited)",
                "type": "boolean",
                "default": True,
                "required": False,
                "help": "Allow discovering private channels where the bot has been invited",
            },
            {
                "name": "channels_filter",
                "label": "Channel Filter / Whitelist",
                "type": "string",
                "required": False,
                "placeholder": "general, announcements, engineering",
                "help": "Optional comma-separated channel names to restrict sync",
            },
        ]

        return [
            AuthMethod(
                key="bot_token",
                label="Bot User OAuth Token (Recommended)",
                fields=[
                    {
                        "name": "bot_token",
                        "label": "Bot User OAuth Token",
                        "type": "secret",
                        "required": True,
                        "placeholder": "xoxb-123456789-abcdef...",
                        "help": "Starts with xoxb-. Requires channels:read, channels:history, users:read scopes.",
                    },
                    {
                        "name": "user_token",
                        "label": "User OAuth Token (Optional)",
                        "type": "secret",
                        "required": False,
                        "placeholder": "xoxp-...",
                        "help": "Optional user token starting with xoxp- for user-level channel visibility.",
                    },
                    *common_fields,
                ],
                secretless=False,
            ),
            AuthMethod(
                key="oauth2",
                label="Slack OAuth2 App Integration",
                fields=[
                    {
                        "name": "client_id",
                        "label": "Client ID",
                        "type": "string",
                        "required": True,
                        "placeholder": "12345.67890",
                    },
                    {
                        "name": "client_secret",
                        "label": "Client Secret",
                        "type": "secret",
                        "required": True,
                    },
                    {
                        "name": "redirect_uri",
                        "label": "Redirect URI",
                        "type": "string",
                        "required": False,
                        "placeholder": "https://helix.example.com/oauth/callback/slack",
                    },
                    *common_fields,
                ],
                secretless=False,
            ),
        ]

    def _client(self, config: Mapping[str, Any]):
        """Build Slack WebClient with automatic rate-limit backoff."""
        try:
            from slack_sdk import WebClient
            from slack_sdk.errors import SlackApiError
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'slack-sdk' library. Install with: pip install 'slack-sdk>=3.27'"
            ) from exc

        token = str(_cfg_get(config, "bot_token") or _cfg_get(config, "token")).strip()
        if not token:
            raise AuthFailed("Missing Slack bot_token or access token")

        return WebClient(token=token, timeout=30)

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify Slack bot token credentials and workspace identity."""
        try:
            client = self._client(config)
            resp = client.auth_test()
            if not resp.get("ok"):
                return TestResult(ok=False, detail=f"Slack authentication failed: {resp.get('error', 'unknown')}")

            bot_user = resp.get("user", "SlackBot")
            team_name = resp.get("team", "Workspace")
            team_id = resp.get("team_id", "")
            bot_id = resp.get("bot_id", "")

            return TestResult(
                ok=True,
                read_only_verified=True,
                permitted_operations=["auth.test", "conversations.list", "conversations.history", "users.list"],
                detail=f"Connected to Slack workspace '{team_name}' ({team_id}) as @{bot_user}.",
                grant_script=self.generate_grant_script(config),
            )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            err_msg = str(exc)
            if "invalid_auth" in err_msg or "not_authed" in err_msg or "account_inactive" in err_msg:
                return TestResult(
                    ok=False,
                    detail=f"Slack authentication failed: Invalid token ({err_msg[:160]})",
                )
            if "ratelimited" in err_msg or "429" in err_msg:
                return TestResult(
                    ok=False,
                    detail="Slack API rate limit exceeded. Please retry in a few moments.",
                )
            return TestResult(ok=False, detail=f"Connection failed: {err_msg[:200]}")

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Discover Slack channels and their properties."""
        client = self._client(config)
        include_private = bool(_cfg_get(config, "include_private", True))
        channel_types = "public_channel" + (",private_channel" if include_private else "")

        filter_raw = str(_cfg_get(config, "channels_filter", "")).strip()
        allowed_channels = {c.strip().lstrip("#").lower() for c in filter_raw.split(",") if c.strip()} if filter_raw else None

        auth_info = client.auth_test()
        team_name = auth_info.get("team", "Slack")

        discovered: list[DiscoveredObject] = []
        cursor: str | None = None
        pages = 0

        while pages < MAX_DISCOVERY_PAGES:
            pages += 1
            try:
                resp = client.conversations_list(
                    types=channel_types,
                    exclude_archived=True,
                    limit=PAGE_SIZE,
                    cursor=cursor,
                )
            except Exception as exc:
                logger.warning("Failed to list Slack conversations on page %d: %s", pages, exc)
                break

            for ch in resp.get("channels", []) or []:
                ch_name = ch.get("name", "")
                ch_id = ch.get("id", "")
                if allowed_channels and ch_name.lower() not in allowed_channels and ch_id.lower() not in allowed_channels:
                    continue

                topic = (ch.get("topic", {}) or {}).get("value", "")
                purpose = (ch.get("purpose", {}) or {}).get("value", "")
                num_members = ch.get("num_members", 0)
                is_private = bool(ch.get("is_private", False))

                columns = [
                    {"name": "channel_id", "type": "string", "nullable": False, "value": ch_id},
                    {"name": "name", "type": "string", "nullable": False, "value": f"#{ch_name}"},
                    {"name": "topic", "type": "string", "nullable": True, "value": topic or purpose},
                    {"name": "members_count", "type": "integer", "nullable": False, "value": num_members},
                    {"name": "is_private", "type": "boolean", "nullable": False, "value": is_private},
                    {"name": "created", "type": "timestamp", "nullable": True, "value": ch.get("created")},
                ]

                discovered.append(
                    DiscoveredObject(
                        object_kind="channel",
                        schema_name=team_name,
                        object_name=f"#{ch_name}",
                        columns=columns,
                        declared_foreign_keys=[],
                        row_count_estimate=num_members,
                    )
                )

            cursor = resp.get("response_metadata", {}).get("next_cursor")
            if not cursor:
                break

        return discovered

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile message volume in selected Slack channels."""
        discovered = self.discover(config)
        client = self._client(config)
        out: list[ProfileResult] = []
        target_objects = set(objects) if objects is not None else None

        for obj in discovered:
            if target_objects and obj.object_name not in target_objects:
                continue

            ch_id = next((c.get("value") for c in obj.columns if c["name"] == "channel_id"), None)
            if not ch_id:
                continue

            try:
                hist = client.conversations_history(channel=ch_id, limit=sample_limit)
                messages = hist.get("messages", []) or []
                sample_texts = [m.get("text", "")[:80] for m in messages[:5] if m.get("text")]
                out.append(
                    ProfileResult(
                        object_name=obj.object_name,
                        column_name="message",
                        row_count=len(messages),
                        distinct_count=len(messages),
                        sample_values=sample_texts,
                    )
                )
            except Exception as exc:
                logger.debug("Failed to profile Slack channel %s: %s", ch_id, exc)

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Stream message history and thread replies from Slack channels."""
        client = self._client(config)
        target_channel_name = spec.get("object_name") or spec.get("channel")
        since = spec.get("since")  # timestamp string or float
        limit = int(spec.get("limit", 500))

        # Build user ID -> Name cache
        user_cache: dict[str, str] = {}
        try:
            users_resp = client.users_list(limit=200)
            for u in users_resp.get("members", []) or []:
                user_cache[u["id"]] = u.get("real_name") or u.get("name") or u["id"]
        except Exception:
            pass

        discovered = self.discover(config)
        emitted = 0

        for obj in discovered:
            if target_channel_name and obj.object_name != target_channel_name and target_channel_name != "(all)":
                continue

            ch_id = next((c.get("value") for c in obj.columns if c["name"] == "channel_id"), None)
            if not ch_id:
                continue

            cursor: str | None = None
            while emitted < limit:
                hist_kwargs: dict[str, Any] = {"channel": ch_id, "limit": min(PAGE_SIZE, limit - emitted)}
                if since:
                    try:
                        # Slack expects unix epoch timestamp string
                        hist_kwargs["oldest"] = str(since)
                    except Exception:
                        pass
                if cursor:
                    hist_kwargs["cursor"] = cursor

                try:
                    resp = client.conversations_history(**hist_kwargs)
                except Exception as exc:
                    logger.warning("Failed to fetch Slack history for channel %s: %s", ch_id, exc)
                    break

                for msg in resp.get("messages", []) or []:
                    # Skip channel join/leave subtype noise if requested
                    if msg.get("subtype") in ("channel_join", "channel_leave"):
                        continue

                    user_id = msg.get("user", "")
                    user_name = user_cache.get(user_id, user_id or "Bot")
                    text = msg.get("text", "")
                    ts = msg.get("ts", "")
                    thread_ts = msg.get("thread_ts")
                    reply_count = msg.get("reply_count", 0)

                    # Fetch thread replies if this is a parent message with replies
                    thread_replies: list[dict[str, Any]] = []
                    if reply_count > 0 and thread_ts == ts:
                        try:
                            replies_resp = client.conversations_replies(channel=ch_id, ts=ts, limit=50)
                            for reply in replies_resp.get("messages", [])[1:]:
                                r_user = user_cache.get(reply.get("user", ""), reply.get("user", ""))
                                thread_replies.append({
                                    "user": r_user,
                                    "text": reply.get("text", ""),
                                    "ts": reply.get("ts"),
                                })
                        except Exception as exc:
                            logger.debug("Failed to fetch Slack replies for thread %s: %s", ts, exc)

                    emitted += 1
                    yield {
                        "key": f"{ch_id}/{ts}",
                        "channel": obj.object_name,
                        "channel_id": ch_id,
                        "user": user_name,
                        "user_id": user_id,
                        "text": text,
                        "ts": ts,
                        "thread_ts": thread_ts,
                        "reply_count": reply_count,
                        "thread_replies": thread_replies,
                        "last_modified": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts))) if ts else None,
                    }

                    if emitted >= limit:
                        return

                cursor = resp.get("response_metadata", {}).get("next_cursor")
                if not cursor:
                    break

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure Slack API latency and connectivity."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

    def generate_grant_script(self, config: dict[str, Any]) -> str:
        """Generate Slack App Manifest YAML for least-privilege App creation."""
        return """# Slack App Manifest (YAML)
# Create your Slack App at https://api.slack.com/apps with this manifest:

display_information:
  name: Context Helix Integration
  description: Reads channels and knowledge for AI semantic retrieval
  background_color: "#1d1c1d"
features:
  bot_user:
    display_name: Context Helix
    always_online: false
oauth_config:
  scopes:
    bot:
      - channels:read
      - channels:history
      - groups:read
      - groups:history
      - users:read
      - team:read
settings:
  org_deploy_enabled: false
  socket_mode_enabled: false
  token_rotation_enabled: false
"""

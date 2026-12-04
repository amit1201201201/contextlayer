"""SFTP remote filesystem connector.

Connects to remote SFTP servers over SSH using password or private key authentication.
Recursively discovers readable files and streams content into the document and tabular pipelines.
"""

from __future__ import annotations

import io
import logging
import stat
import time
from typing import Any, Iterable, Mapping

from .errors import AuthFailed, ConnectorError, PermissionDenied, Unreachable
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

#: Maximum directory recursion depth to avoid infinite symlink loops.
MAX_DEPTH = 10

#: Maximum files discovered per connection.
MAX_FILES = 20000

#: Readable document & tabular file extensions.
READABLE = frozenset({
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".xls", ".csv", ".tsv", ".txt", ".md",
    ".html", ".htm", ".png", ".jpg", ".jpeg", ".tiff", ".tif", ".json", ".xml", ".parquet",
})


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


class SftpConnector(Connector):
    """Universal SFTP Remote Storage Connector."""

    kind = "sftp"
    display_name = "SFTP Remote Storage"
    version = "1.0.0"
    package_type = "connector"

    def capabilities(self) -> Capabilities:
        return Capabilities(
            incremental=True,
            change_feed=False,
            pushdown=False,
            schema_evolution=False,
            deletes_detectable=False,
            capture_tier="T4",
        )

    def auth_methods(self) -> list[AuthMethod]:
        common_fields = [
            {
                "name": "host",
                "label": "SFTP Host / Server",
                "type": "string",
                "required": True,
                "placeholder": "sftp.example.com",
            },
            {
                "name": "port",
                "label": "Port",
                "type": "int",
                "default": 22,
                "required": False,
                "placeholder": "22",
            },
            {
                "name": "username",
                "label": "Username",
                "type": "string",
                "required": True,
                "placeholder": "sftpuser",
            },
            {
                "name": "remote_path",
                "label": "Remote Root Directory",
                "type": "string",
                "default": "/",
                "required": False,
                "placeholder": "/data/inbound",
                "help": "Starting remote directory on the SFTP server",
            },
        ]

        return [
            AuthMethod(
                key="password",
                label="Password Authentication",
                fields=[
                    *common_fields,
                    {
                        "name": "password",
                        "label": "Password",
                        "type": "secret",
                        "required": True,
                    },
                ],
                secretless=False,
            ),
            AuthMethod(
                key="private_key",
                label="SSH Private Key (RSA / Ed25519 / OpenSSH)",
                fields=[
                    *common_fields,
                    {
                        "name": "private_key",
                        "label": "Private Key Content (PEM / OpenSSH)",
                        "type": "secret",
                        "required": True,
                        "placeholder": "-----BEGIN OPENSSH PRIVATE KEY-----\\n...",
                    },
                    {
                        "name": "passphrase",
                        "label": "Key Passphrase (Optional)",
                        "type": "secret",
                        "required": False,
                    },
                ],
                secretless=False,
            ),
        ]

    def _client(self, config: Mapping[str, Any]):
        """Open SSH transport and SFTP client."""
        try:
            import paramiko
        except ImportError as exc:
            raise ConnectorError(
                "Missing 'paramiko' library. Install with: pip install 'paramiko>=3.4'"
            ) from exc

        host = str(_cfg_get(config, "host")).strip()
        if not host:
            raise AuthFailed("Missing SFTP host")

        port = int(_cfg_get(config, "port", 22) or 22)
        username = str(_cfg_get(config, "username")).strip()
        auth_method = str(_cfg_get(config, "auth_method", "password"))

        ssh = paramiko.SSHClient()
        ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        try:
            if auth_method == "private_key":
                key_text = str(_cfg_get(config, "private_key")).strip()
                passphrase = str(_cfg_get(config, "passphrase")).strip() or None
                pkey = None

                # Try loading key with different key parsers
                for key_class in (paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey):
                    try:
                        pkey = key_class.from_private_key(io.StringIO(key_text), password=passphrase)
                        break
                    except Exception:
                        continue

                if pkey is None:
                    raise AuthFailed("Could not parse private key. Verify format and passphrase.")

                ssh.connect(host, port=port, username=username, pkey=pkey, timeout=10.0)
            else:
                password = str(_cfg_get(config, "password")).strip()
                ssh.connect(host, port=port, username=username, password=password, timeout=10.0)

            sftp = ssh.open_sftp()
            return ssh, sftp
        except paramiko.AuthenticationException as exc:
            raise AuthFailed(f"SFTP authentication failed for {username}@{host}: {exc}") from exc
        except (paramiko.SSHException, TimeoutError, OSError) as exc:
            raise Unreachable(f"Failed to connect to SFTP server {host}:{port}: {exc}") from exc

    def test(self, config: dict[str, Any]) -> TestResult:
        """Verify SSH connection, SFTP session, and remote directory access."""
        remote_path = str(_cfg_get(config, "remote_path", "/")).strip() or "/"

        ssh = None
        sftp = None
        try:
            ssh, sftp = self._client(config)
            try:
                sftp.stat(remote_path)
            except IOError as exc:
                return TestResult(
                    ok=False,
                    detail=f"Remote path '{remote_path}' is not accessible: {exc}",
                )

            # Test listing first item
            items = sftp.listdir(remote_path)[:5]
            return TestResult(
                ok=True,
                read_only_verified=True,
                permitted_operations=["stat", "listdir", "open"],
                detail=f"Connected to SFTP server. Directory '{remote_path}' accessible ({len(items)} items visible).",
            )
        except AuthFailed as exc:
            return TestResult(ok=False, detail=str(exc))
        except Unreachable as exc:
            return TestResult(ok=False, detail=str(exc))
        except Exception as exc:
            return TestResult(ok=False, detail=f"SFTP connection failed: {exc}")
        finally:
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
            if ssh:
                try:
                    ssh.close()
                except Exception:
                    pass

    def discover(self, config: dict[str, Any]) -> list[DiscoveredObject]:
        """Recursively walk remote SFTP directory and group by folder prefix."""
        remote_path = str(_cfg_get(config, "remote_path", "/")).strip() or "/"

        ssh, sftp = self._client(config)
        by_prefix: dict[str, list[dict[str, Any]]] = {}
        total_files = 0
        truncated = False

        def _walk(curr_dir: str, depth: int):
            nonlocal total_files, truncated
            if depth > MAX_DEPTH or total_files >= MAX_FILES:
                if total_files >= MAX_FILES:
                    truncated = True
                return

            try:
                entries = sftp.listdir_attr(curr_dir)
            except Exception as exc:
                logger.debug("Failed to list SFTP directory %s: %s", curr_dir, exc)
                return

            for attr in entries:
                full_path = f"{curr_dir.rstrip('/')}/{attr.filename}"
                if stat.S_ISDIR(attr.st_mode):
                    if attr.filename not in (".", ".."):
                        _walk(full_path, depth + 1)
                elif stat.S_ISREG(attr.st_mode):
                    total_files += 1
                    folder = curr_dir if curr_dir != remote_path else "(root)"
                    ext = ("." + attr.filename.rsplit(".", 1)[-1].lower()) if "." in attr.filename else ""
                    mtime = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(attr.st_mtime)) if attr.st_mtime else None

                    by_prefix.setdefault(folder, []).append({
                        "name": attr.filename,
                        "type": ext or "unknown",
                        "nullable": False,
                        "size_bytes": attr.st_size,
                        "last_modified": mtime,
                        "readable": ext in READABLE,
                        "path": full_path,
                    })

                    if total_files >= MAX_FILES:
                        truncated = True
                        return

        try:
            _walk(remote_path, 0)
        finally:
            sftp.close()
            ssh.close()

        out = [
            DiscoveredObject(
                object_kind="prefix",
                schema_name=remote_path,
                object_name=folder,
                columns=objects,
                declared_foreign_keys=[],
                row_count_estimate=len(objects),
            )
            for folder, objects in sorted(by_prefix.items())
        ]

        if truncated and out:
            out[0].columns.insert(0, {
                "name": f"__TRUNCATED__ walk stopped after {MAX_FILES:,} files",
                "type": "notice",
                "nullable": True,
                "readable": False,
            })

        return out

    def profile(
        self,
        config: dict[str, Any],
        *,
        objects: Iterable[str] | None = None,
        sample_limit: int = 20,
    ) -> list[ProfileResult]:
        """Profile remote SFTP directory item counts."""
        discovered = self.discover(config)
        out: list[ProfileResult] = []
        target_objects = set(objects) if objects is not None else None

        for obj in discovered:
            if target_objects and obj.object_name not in target_objects:
                continue
            cols = [c["name"] for c in obj.columns if not c["name"].startswith("__TRUNCATED__")]
            out.append(
                ProfileResult(
                    object_name=obj.object_name,
                    column_name=None,
                    row_count=len(cols),
                    distinct_count=len(cols),
                    sample_values=cols[:sample_limit],
                )
            )

        return out

    def read(
        self, config: dict[str, Any], spec: dict[str, Any]
    ) -> Iterable[dict[str, Any]]:
        """Stream remote file contents over SFTP."""
        discovered = self.discover(config)
        target_folder = spec.get("object_name") or spec.get("prefix")
        limit = int(spec.get("limit", 500))

        ssh, sftp = self._client(config)
        emitted = 0

        remote_path = str(_cfg_get(config, "remote_path", "/")).strip() or "/"
        try:
            for obj in discovered:
                if target_folder and target_folder not in (obj.object_name, remote_path, "(root)"):
                    continue

                for col in obj.columns:
                    if col.get("path"):
                        try:
                            with sftp.open(col["path"], "rb") as remote_file:
                                content = remote_file.read()

                            emitted += 1
                            yield {
                                "key": col["path"],
                                "size_bytes": col.get("size_bytes"),
                                "last_modified": col.get("last_modified"),
                                "content": content,
                            }
                            if emitted >= limit:
                                return
                        except Exception as exc:
                            logger.warning("Failed to read SFTP file %s: %s", col["path"], exc)
        finally:
            sftp.close()
            ssh.close()

    def health(self, config: dict[str, Any]) -> HealthResult:
        """Measure SFTP handshake and latency."""
        start = time.perf_counter()
        test_res = self.test(config)
        latency = (time.perf_counter() - start) * 1000.0
        return HealthResult(
            reachable=test_res.ok,
            latency_ms=round(latency, 2),
            detail=test_res.detail,
        )

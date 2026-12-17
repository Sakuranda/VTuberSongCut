"""Explicit server opt-in; desktop remains bound to loopback without a password."""
from dataclasses import dataclass
import base64
import binascii
import hashlib
import hmac
from ipaddress import ip_address, ip_network
import os
from urllib.parse import urlsplit


# RFC 1918, Tailscale IPv4 (shared address space) and IPv6 unique-local addresses.
_LAN_NETWORKS = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                      "100.64.0.0/10", "fc00::/7")))


@dataclass(frozen=True)
class ServerConfig:
    enabled: bool = False
    username: str = ""
    password: str = ""
    origin: str = ""
    host: str = "127.0.0.1"
    port: int = 8765
    trusted_lan: bool = False
    extra_hosts: tuple[str, ...] = ()
    extra_origins: tuple[str, ...] = ()

    @property
    def listen_hosts(self) -> tuple[str, ...]:
        return (self.host, *self.extra_hosts)

    @classmethod
    def load(cls):
        enabled = os.environ.get("SONGCUT_SERVER", "0") == "1"
        raw_host = os.environ.get("SONGCUT_HOST", "127.0.0.1")
        port = int(os.environ.get("SONGCUT_PORT", "8765"))
        if not 1 <= port <= 65535:
            raise ValueError("SONGCUT_PORT must be between 1 and 65535")
        if not enabled:
            if raw_host not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("Non-loopback binding requires SONGCUT_SERVER=1")
            return cls(host=raw_host, port=port)
        trusted_lan = os.environ.get("SONGCUT_TRUSTED_LAN") == "1"
        hosts: list[str] = []
        authorities: dict[str, str] = {}
        if trusted_lan:
            parts = [part.strip() for part in raw_host.split(",")]
            if not parts or any(not part for part in parts):
                raise ValueError("SONGCUT_TRUSTED_LAN requires private IP(s) in SONGCUT_HOST")
            for item in parts:
                try:
                    address = ip_address(item)
                except ValueError:
                    raise ValueError("SONGCUT_TRUSTED_LAN requires one private IP in SONGCUT_HOST") from None
                if "%" in item or not any(address in network for network in _LAN_NETWORKS):
                    raise ValueError("SONGCUT_TRUSTED_LAN requires one private IP in SONGCUT_HOST")
                normalized_host = str(address)
                if normalized_host not in hosts:
                    hosts.append(normalized_host)
                    authorities[normalized_host] = f"[{normalized_host}]" if address.version == 6 else normalized_host
            host = hosts[0]
            default_origin = ",".join(
                f"http://{authorities[h]}" + (f":{port}" if port != 80 else "") for h in hosts
            )
            username = password = ""
        else:
            host = raw_host
            hosts = [host]
            username = os.environ.get("SONGCUT_SERVER_USERNAME", "")
            password = os.environ.get("SONGCUT_SERVER_PASSWORD", "")
            if not username or ":" in username or not password or len(password) < 16:
                raise ValueError("Server mode requires SONGCUT_SERVER_USERNAME and a password of at least 16 characters")
            default_origin = "http://localhost:8765"
        raw_origin = os.environ.get("SONGCUT_PUBLIC_ORIGIN", default_origin)
        origin_parts = [part.strip() for part in raw_origin.split(",")] if trusted_lan else [raw_origin]
        if not origin_parts or any(not part for part in origin_parts):
            raise ValueError("SONGCUT_PUBLIC_ORIGIN must be one exact http(s) origin")
        origins: list[str] = []
        seen_hosts: set[str] = set()
        for item in origin_parts:
            parsed = urlsplit(item)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None or parsed.path not in {"", "/"}
                    or parsed.query or parsed.fragment or "*" in item):
                raise ValueError("SONGCUT_PUBLIC_ORIGIN must be one exact http(s) origin")
            # Reject invalid/out-of-range ports at startup, before accepting traffic.
            origin_port = parsed.port
            if trusted_lan:
                default_port = 443 if parsed.scheme == "https" else 80
                try:
                    origin_host = str(ip_address(parsed.hostname))
                except ValueError:
                    raise ValueError("SONGCUT_PUBLIC_ORIGIN must match SONGCUT_HOST and SONGCUT_PORT in trusted LAN mode") from None
                if origin_host not in authorities or (origin_port if origin_port is not None else default_port) != port:
                    raise ValueError("SONGCUT_PUBLIC_ORIGIN must match SONGCUT_HOST and SONGCUT_PORT in trusted LAN mode")
                seen_hosts.add(origin_host)
                normalized = f"{parsed.scheme}://{authorities[origin_host]}" + (f":{port}" if port != default_port else "")
            else:
                normalized = item.rstrip("/")
            if normalized not in origins:
                origins.append(normalized)
        if trusted_lan and seen_hosts != set(hosts):
            raise ValueError("SONGCUT_PUBLIC_ORIGIN must match SONGCUT_HOST and SONGCUT_PORT in trusted LAN mode")
        return cls(True, username, password, origins[0], host, port, trusted_lan,
                   tuple(hosts[1:]), tuple(origins[1:]))

    @property
    def allowed_hosts(self):
        if self.enabled:
            allowed = {"127.0.0.1", "localhost"}
            for item in (self.origin, *self.extra_origins):
                hostname = urlsplit(item).hostname
                if hostname:
                    allowed.add(f"[{hostname}]" if ":" in hostname else hostname)
            return list(allowed)
        return ["127.0.0.1", "localhost", "testserver"]

    @property
    def allowed_origins(self):
        if self.enabled:
            return {self.origin, *self.extra_origins}
        return {f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}",
                "http://127.0.0.1:5173", "http://localhost:5173"}

    def authenticate(self, authorization: str):
        """Compare fixed-length digests; never include supplied credentials in errors."""
        try:
            scheme, encoded = authorization.split(" ", 1)
            if scheme.lower() != "basic" or len(encoded) > 8192:
                return False
            supplied = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, password = supplied.split(":", 1)
        except (ValueError, UnicodeError, binascii.Error):
            return False
        user_matches = hmac.compare_digest(hashlib.sha256(username.encode()).digest(),
                                           hashlib.sha256(self.username.encode()).digest())
        password_matches = hmac.compare_digest(hashlib.sha256(password.encode()).digest(),
                                               hashlib.sha256(self.password.encode()).digest())
        return user_matches & password_matches

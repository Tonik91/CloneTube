import string
from collections.abc import Mapping
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import SecretStr
from sqlalchemy import URL


BACKEND_ROOT = Path(__file__).resolve().parents[1]


class DatabaseSettings:
    def __init__(self, environment: Mapping[str, str]):
        password = read_secret(environment["DB_PASSWORD_FILE"])
        self.url = URL.create(
            "postgresql+psycopg",
            host=environment.get("DB_HOST", "postgres"),
            port=int(environment.get("DB_PORT", "5432")),
            database=environment.get("DB_NAME", "clonetube"),
            username=environment["DB_USER"],
            password=password.get_secret_value(),
        )


def read_secret(path: str) -> SecretStr:
    value = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    if not value:
        raise ValueError("Configured secret file is empty")
    return SecretStr(value)


DEMO_LAN_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def demo_lan_http(hostname: str | None, environment: Mapping[str, str]) -> bool:
    if environment.get("CLONETUBE_PROFILE") != "demo" or not hostname:
        return False
    if hostname != environment.get("CLONETUBE_DEMO_LAN_IP"):
        return False
    try:
        address = IPv4Address(hostname)
    except ValueError:
        return False
    return any(address in network for network in DEMO_LAN_NETWORKS)


class AuthSettings:
    def __init__(self, environment: Mapping[str, str]):
        origin = environment["CLONETUBE_ORIGIN"]
        try:
            parsed = urlsplit(origin)
            hostname, port = parsed.hostname, parsed.port
        except ValueError as error:
            raise ValueError("Invalid configured application origin") from error
        if parsed.scheme == "https":
            default_port = 443
        elif (
            parsed.scheme == "http"
            and environment.get("CLONETUBE_PROFILE") != "production"
            and (hostname in {"localhost", "127.0.0.1", "::1"} or demo_lan_http(hostname, environment))
        ):
            default_port = 80
        else:
            raise ValueError("Application origin must use HTTPS, loopback HTTP or explicitly enabled demo LAN HTTP")
        if not hostname:
            raise ValueError("Application origin requires a hostname")
        host = f"[{hostname}]" if ":" in hostname else hostname
        suffix = f":{port}" if port is not None and port != default_port else ""
        if origin != f"{parsed.scheme}://{host}{suffix}":
            raise ValueError("Application origin must use canonical serialization")

        secret = read_secret(environment["CSRF_SECRET_FILE"]).get_secret_value()
        if len(secret) != 64 or any(character not in string.hexdigits for character in secret):
            raise ValueError("CSRF signing key must contain 64 hexadecimal digits")
        self.origin = origin
        self.secure = parsed.scheme == "https"
        self.csrf_key = bytes.fromhex(secret)

"""Find IMAP/SMTP settings from an email address (Thunderbird's ISPDB, the domain's autoconfig, then guesses)."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Callable, Literal

import httpx

from .accounts import ServerSettings

TIMEOUT = 5
MAX_XML = 64 * 1024
MICROSOFT_DOMAINS = ("outlook.com", "hotmail.", "live.", "msn.com")
GOOGLE_DOMAINS = ("gmail.com", "googlemail.com")
_SOCKET = {"SSL": "ssl", "STARTTLS": "starttls"}


@dataclass(frozen=True)
class Detected:
    address: str
    options: list[Literal["hostinger", "imap"]] = field(default_factory=list)
    imap: ServerSettings | None = None
    smtp: ServerSettings | None = None
    username: str = ""
    note: str = ""          # gmail_app_password | guessed | ""
    unsupported: str = ""   # microsoft | ""


def dns_mx(domain: str) -> list[str]:
    try:
        import dns.resolver
        ans = dns.resolver.resolve(domain, "MX", lifetime=TIMEOUT)
        return [str(r.exchange).rstrip(".").lower() for r in ans]
    except Exception:  # noqa: BLE001 - no MX info is fine
        return []


def _is_microsoft(domain: str, mx: list[str]) -> bool:
    if domain == "outlook.com" or domain == "msn.com" or domain.startswith(("hotmail.", "live.")):
        return True
    return any(m.endswith(".protection.outlook.com") for m in mx)


def _is_google(domain: str, mx: list[str]) -> bool:
    return domain in GOOGLE_DOMAINS or any(m.endswith(("google.com", "googlemail.com")) for m in mx)


def _parse(xml: str, address: str) -> tuple[ServerSettings, ServerSettings, str] | None:
    if len(xml) > MAX_XML or "<!DOCTYPE" in xml.upper():
        return None
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return None
    local = address.split("@")[0]

    def pick(tag, kind):
        for s in root.iter(tag):
            if s.get("type") != kind:
                continue
            sec = _SOCKET.get((s.findtext("socketType") or "").strip().upper())
            host = (s.findtext("hostname") or "").strip().lower()
            try:
                port = int((s.findtext("port") or "").strip())
            except ValueError:
                continue
            if sec and host:
                user = (s.findtext("username") or "%EMAILADDRESS%").strip()
                user = user.replace("%EMAILADDRESS%", address).replace("%EMAILLOCALPART%", local)
                return ServerSettings(host, port, sec), user
        return None

    inc, out = pick("incomingServer", "imap"), pick("outgoingServer", "smtp")
    if not inc or not out:
        return None
    return inc[0], out[0], inc[1]


def _fetch(http: httpx.Client, url: str) -> str | None:
    try:
        r = http.get(url, timeout=TIMEOUT, follow_redirects=True)
        if r.status_code == 200 and len(r.content) <= MAX_XML:
            return r.text
    except Exception:  # noqa: BLE001 - any failure falls through to the next source
        pass
    return None


def detect(address: str, http: httpx.Client, mx_lookup: Callable[[str], list[str]] = dns_mx) -> Detected:
    address = address.strip().lower()
    if address.count("@") != 1 or not all(address.split("@")):
        raise ValueError("not an email address")
    domain = address.split("@")[1]
    mx = mx_lookup(domain)
    if _is_microsoft(domain, mx):
        return Detected(address, [], unsupported="microsoft")
    if _is_google(domain, mx):
        return Detected(address, ["imap"], ServerSettings("imap.gmail.com", 993, "ssl"),
                        ServerSettings("smtp.gmail.com", 465, "ssl"), address, note="gmail_app_password")
    if any(m.endswith(".hostinger.com") for m in mx):
        return Detected(address, ["hostinger", "imap"], ServerSettings("imap.hostinger.com", 993, "ssl"),
                        ServerSettings("smtp.hostinger.com", 465, "ssl"), address)
    for url in (f"https://autoconfig.thunderbird.net/v1.1/{domain}",
                f"https://autoconfig.{domain}/mail/config-v1.1.xml?emailaddress={address}"):
        xml = _fetch(http, url)
        found = _parse(xml, address) if xml else None
        if found:
            return Detected(address, ["imap"], found[0], found[1], found[2])
    return Detected(address, ["imap"], ServerSettings(f"imap.{domain}", 993, "ssl"),
                    ServerSettings(f"smtp.{domain}", 465, "ssl"), address, note="guessed")

"""Who may talk to this phone, and what may go into a SIP URI. No pjsua2 here.

PJSIP listens on a local port and, left alone, accepts an INVITE, SUBSCRIBE
or NOTIFY from anyone who can reach that port. For a softphone that answers
intercom calls by itself, that is a hot microphone for anyone on the network:
a forged INVITE with "Call-Info: ...;answer-after=0;intercom" would open it.

So requests are checked against the PBX's addresses: those its host name
resolves to, plus the address that actually answered our REGISTER. Only
those (and hosts the user lists in [phone] trusted_hosts) may ring us or ask
for an auto-answer.

Dial strings, server names and display names are also checked here before
they are pasted into SIP URIs, so a number like "100@attacker.example" or a
display name containing a quote can't change where a request goes.
"""

import ipaddress
import logging
import re
import socket
import time

log = logging.getLogger(__name__)

# Digits, keypad keys, letters (named extensions such as "agent+101", park
# lots) and the few separators FusionPBX uses. No "@", ";", ">", spaces or
# quotes: those would end the user part of a URI.
_DIAL_RE = re.compile(r"[0-9A-Za-z*#+_.\-]{1,64}")
# RFC 1123 host names, IPv4, or a bracketed / bare IPv6 address.
_HOSTNAME_RE = re.compile(
    r"(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*\.?")
_DISPLAY_BAD = set('"\\<>\r\n\t\0')

RESOLVE_RETRY_S = 60   # re-resolve the PBX at most this often when a check fails


def is_dial_string(text: str) -> bool:
    return bool(_DIAL_RE.fullmatch(text or ""))


def check_dial_string(text: str) -> str:
    """`text` if it is safe as the user part of a SIP URI; raises ValueError."""
    if not is_dial_string(text):
        raise ValueError(f"not a dialable number: {text!r}")
    return text


def is_host(text: str) -> bool:
    """A DNS name, IPv4 address or IPv6 address (bracketed or not)."""
    if not text:
        return False
    bare = text[1:-1] if text.startswith("[") and text.endswith("]") else text
    try:
        ipaddress.ip_address(bare)
        return True
    except ValueError:
        pass
    return bare == text and bool(_HOSTNAME_RE.fullmatch(text))


def uri_host(host: str) -> str:
    """The host as it goes into a SIP URI: IPv6 in brackets."""
    try:
        if ipaddress.ip_address(host).version == 6:
            return f"[{host}]"
    except ValueError:
        pass
    return host


def is_display_name(text: str) -> bool:
    return len(text) <= 80 and not (set(text) & _DISPLAY_BAD)


def source_ip(src_address: str) -> str:
    """'192.0.2.10:5060' -> '192.0.2.10', '[2001:db8::1]:5061' -> '2001:db8::1'.
    Returns "" if it isn't an address."""
    text = (src_address or "").strip()
    if text.startswith("["):
        host = text[1:].partition("]")[0]
    elif text.count(":") == 1:
        host = text.partition(":")[0]
    else:
        host = text   # no port, or a bare IPv6 address
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return ""


def resolve(host: str) -> set[str]:
    """Every address `host` resolves to (empty if it doesn't)."""
    bare = host[1:-1] if host.startswith("[") else host
    try:
        return {str(ipaddress.ip_address(info[4][0]))
                for info in socket.getaddrinfo(bare, None, proto=socket.IPPROTO_UDP)}
    except (OSError, ValueError, UnicodeError):
        return set()


class PbxTrust:
    """The set of addresses allowed to send us requests."""

    def __init__(self, resolver=resolve, clock=time.monotonic):
        self._resolve = resolver
        self._clock = clock
        self._hosts: list[str] = []
        self._resolved: set[str] = set()
        self._learned: set[str] = set()   # where our REGISTER was answered from
        self._resolved_at = None

    def set_hosts(self, hosts: list[str]):
        """The PBX host name plus any extra trusted hosts; resolves them now."""
        self._hosts = [h for h in hosts if h]
        self._learned.clear()
        self._refresh()

    def learn(self, src_address: str):
        """Trust the address that answered our REGISTER (a 2xx on our own
        transaction, so it can't be guessed by an outsider)."""
        ip = source_ip(src_address)
        if ip and ip not in self._learned:
            self._learned.add(ip)
            log.info("PBX answers from %s", ip)

    def addresses(self) -> set[str]:
        return self._resolved | self._learned

    def is_trusted(self, src_address: str) -> bool:
        ip = source_ip(src_address)
        if not ip:
            return False
        if ip in self.addresses():
            return True
        # DNS may have changed since we looked; look again, but not on every
        # packet a scanner sends.
        if self._resolved_at is None or self._clock() - self._resolved_at >= RESOLVE_RETRY_S:
            self._refresh()
            return ip in self.addresses()
        return False

    def _refresh(self):
        self._resolved = set().union(*(self._resolve(h) for h in self._hosts)) if self._hosts else set()
        self._resolved_at = self._clock()

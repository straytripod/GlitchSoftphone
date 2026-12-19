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
    """The set of addresses allowed to send us requests.

    The host names are looked up when the account registers (PJSIP looks the
    PBX up at that point too), never while checking a request: requests are
    handled on the GUI thread, and a stranger's packets must not be able to
    freeze it with slow DNS lookups. If the PBX's address changes, the
    address that answers the next REGISTER is learned instead.
    """

    def __init__(self, resolver=resolve):
        self._resolve = resolver
        self._hosts: list[str] = []
        self._resolved: set[str] = set()
        self._learned: set[str] = set()   # where our REGISTER was answered from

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
        return ip in self.addresses()

    def _refresh(self):
        self._resolved = set().union(*(self._resolve(h) for h in self._hosts)) if self._hosts else set()


class RefusalLog:
    """Logs refused requests without letting a flood fill the log.

    Each refused INVITE or SUBSCRIBE used to get its own warning, so a
    stream of forged requests meant a stream of log lines (and CPU to write
    them). Now the first few in each minute are logged in full, then one
    line says how many more there were."""

    WINDOW_S = 60
    DETAILED = 5

    def __init__(self, logger=log, clock=time.monotonic):
        self._log = logger
        self._clock = clock
        self._start = None
        self._count = 0

    def refused(self, message: str, *args):
        self._roll(self._clock())
        self._count += 1
        if self._count <= self.DETAILED:
            self._log.warning(message, *args)
        elif self._count == self.DETAILED + 1:
            self._log.warning("Many requests refused: only counting them for the next %s s",
                              self.WINDOW_S)

    def flush(self):
        """Write the summary once the minute is over (called often)."""
        if self._count:
            self._roll(self._clock())

    def _roll(self, now: float):
        if self._start is not None and now - self._start < self.WINDOW_S:
            return
        if self._count > self.DETAILED:
            self._log.warning("Refused %s more requests in the last %s s",
                              self._count - self.DETAILED, self.WINDOW_S)
        self._start, self._count = now, 0

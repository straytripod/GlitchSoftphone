"""Recognise intercom and paging calls from an incoming INVITE. No pjsua2 here.

PBXs ask a phone to answer by itself with one of these headers:

  Call-Info: <sip:pbx>;answer-after=0       (FusionPBX page.lua, many others)
  Alert-Info: Auto Answer / Ring Answer      (FusionPBX, Polycom style)
  Alert-Info: <http://x>;info=alert-autoanswer  (Cisco/Grandstream style)
  Answer-Mode: Auto                          (RFC 5373)

FusionPBX sends the same headers for one-way pages and two-way intercom
calls, so we use a convention set on the PBX: the word "intercom" in Call-Info
or Alert-Info marks an intercom call; every other auto-answer request is a
page. FreeSWITCH drops an Alert-Info header that page.lua tries to add, so on
FusionPBX the marker goes in Call-Info:

  Call-Info: <sip:pbx>;answer-after=0;intercom

See docs/FUSIONPBX.md for the dialplan change.

These headers are only *requests*. Anyone who can reach the phone's SIP
port can write them, so the engine honours them only for INVITEs from the
PBX (app/sip/trust.py), and opens the microphone for an intercom only when
the INVITE also came over TCP or TLS ("secure": a connection, so the
sender can't be faked). Over UDP an intercom is answered
with the microphone muted, and the user unmutes to talk back.

The INVITE's SDP is checked too: it says where our audio goes and where
the caller's audio comes from. FusionPBX relays call audio through itself,
so a genuine page or intercom names the PBX's own address. A UDP INVITE
faked to look like it came from the PBX can name any address, which would
make us auto-play the forger's audio as a "page" (or send our microphone
to them). If any media address isn't the PBX's, the call rings normally.
"""

import ipaddress

import re
from dataclasses import dataclass
from enum import Enum

_ANSWER_AFTER_RE = re.compile(r"answer-after\s*=\s*(\d{1,6})", re.IGNORECASE)
MAX_DELAY_S = 10   # a huge answer-after would overflow Qt's timer
_AUTO_ALERTS = ("auto answer", "auto-answer", "autoanswer", "ring answer", "intercom")


class AutoKind(Enum):
    INTERCOM = "intercom"   # one handset, two-way: mic on
    PAGE = "page"           # one-way announcement: mic muted, on the ringer


@dataclass(frozen=True)
class AutoAnswer:
    kind: AutoKind
    delay_s: int = 0        # the PBX's answer-after, in seconds (capped)
    # From the PBX over TCP/TLS: the microphone may open. Set by the engine.
    secure: bool = False


def _headers(whole_msg: str) -> list[tuple[str, str]]:
    """(lower-case name, value) pairs from a raw SIP message's header part."""
    head = whole_msg.split("\r\n\r\n", 1)[0]
    pairs = []
    for line in head.split("\r\n")[1:]:   # skip the request line
        name, sep, value = line.partition(":")
        if sep:
            pairs.append((name.strip().lower(), value.strip()))
    return pairs


def sdp_media_addresses(whole_msg: str) -> set[str] | None:
    """Every address the INVITE's SDP sends audio/RTCP to.

    The session-level c= line counts for every m= section without its own;
    sections with port 0 (declined) are skipped. Returns None if there's no
    SDP with a usable address, or an address isn't an IP (a host name)."""
    from app.sip.mwi import sip_body
    body = sip_body(whole_msg) if ("\r\n\r\n" in whole_msg or "\n\n" in whole_msg) else ""
    lines = [line.strip() for line in body.splitlines()]
    session_addr, media = None, []   # media: [port, own address or None, extra addresses]
    for line in lines:
        key, _, value = line.partition("=")
        if key == "m":
            parts = value.split()
            media.append([parts[1].split("/")[0] if len(parts) > 1 else "0", None, []])
        elif key == "c":
            parts = value.split()
            addr = parts[2].split("/")[0] if len(parts) >= 3 else ""
            if media:
                media[-1][1] = addr
            else:
                session_addr = addr
        elif key == "a" and value.lower().startswith("rtcp:") and media:
            # a=rtcp:<port> IN IP4 <address>: RTCP may go elsewhere
            parts = value.split()
            if len(parts) >= 4:
                media[-1][2].append(parts[3])
    addresses = set()
    for port, own, extra in media:
        if port == "0":
            continue
        for addr in [own or session_addr, *extra]:
            try:
                addresses.add(str(ipaddress.ip_address(addr or "")))
            except ValueError:
                return None
    return addresses or None


def media_from(whole_msg: str, allowed: set[str]) -> bool:
    """True if all of the INVITE's audio goes to and from `allowed` addresses."""
    addresses = sdp_media_addresses(whole_msg)
    return addresses is not None and addresses <= allowed


def classify_auto_answer(whole_msg: str) -> AutoAnswer | None:
    """AutoAnswer if the INVITE asks to be answered automatically, else None."""
    markers, delay, auto = [], 0, False   # markers: header values that may say "intercom"
    for name, value in _headers(whole_msg):
        if name == "call-info":
            match = _ANSWER_AFTER_RE.search(value)
            if match:
                auto, delay = True, min(int(match.group(1)), MAX_DELAY_S)
                markers.append(value.lower())
        elif name == "alert-info":
            text = value.lower()
            markers.append(text)
            if "alert-autoanswer" in text or any(word in text for word in _AUTO_ALERTS):
                auto = True
        elif name == "answer-mode" and value.lower().startswith("auto"):
            auto = True
    if not auto:
        return None
    kind = AutoKind.INTERCOM if any("intercom" in m for m in markers) else AutoKind.PAGE
    return AutoAnswer(kind, delay)

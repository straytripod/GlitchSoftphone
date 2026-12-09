"""Security checks: who may ring us, auto-answer, and what goes into SIP URIs.

Run with:  QT_QPA_PLATFORM=offscreen python -m pytest tests
No PJSIP needed: the phone service is driven through a fake engine.
"""

import os
import stat

import pytest

from app.config import AppConfig, ConfigError, _check_account, parse_config
from app.directory import DirectoryError, parse_entries
from app.sip.intercom import MAX_DELAY_S, AutoKind, classify_auto_answer
from app.sip.trust import PbxTrust, is_dial_string, is_host, source_ip, uri_host

INTERCOM_INVITE = ("INVITE sip:101@192.0.2.50 SIP/2.0\r\n"
                   "Call-Info: <sip:pbx>;answer-after=0;intercom\r\n\r\n")


# --- trust.py -------------------------------------------------------------

@pytest.mark.parametrize("text", ["101", "*8101", "agent+101", "+15551234567", "park_5901"])
def test_dial_strings_allowed(text):
    assert is_dial_string(text)


@pytest.mark.parametrize("text", ["", "100@evil.example", "1;transport=tcp", "1>", '1"',
                                  "1 2", "1\r\nVia: x", "a" * 65])
def test_dial_strings_refused(text):
    assert not is_dial_string(text)


def test_hosts():
    assert is_host("pbx.example.com") and is_host("192.0.2.10") and is_host("2001:db8::1")
    assert is_host("[2001:db8::1]")
    for bad in ("", "pbx.example.com>", "a b", "pbx;lr", "evil@pbx", "x" * 300):
        assert not is_host(bad)
    assert uri_host("2001:db8::1") == "[2001:db8::1]"


def test_source_ip():
    assert source_ip("192.0.2.10:5060") == "192.0.2.10"
    assert source_ip("[2001:db8::1]:5061") == "2001:db8::1"
    assert source_ip("") == "" and source_ip("garbage") == ""


def test_trust_only_pbx_and_learned_address():
    now = [0.0]
    trust = PbxTrust(resolver=lambda h: {"192.0.2.10"} if h == "pbx" else set(),
                     clock=lambda: now[0])
    trust.set_hosts(["pbx"])
    assert trust.is_trusted("192.0.2.10:5060")
    assert not trust.is_trusted("198.51.100.7:5060")
    trust.learn("203.0.113.5:5061")     # where REGISTER was answered from
    assert trust.is_trusted("203.0.113.5:40000")


def test_trust_rate_limits_dns():
    calls = []
    now = [0.0]
    trust = PbxTrust(resolver=lambda h: calls.append(h) or {"192.0.2.10"}, clock=lambda: now[0])
    trust.set_hosts(["pbx"])
    for _ in range(50):
        trust.is_trusted("198.51.100.7:5060")
    assert len(calls) == 1          # a scanner can't make us hammer DNS
    now[0] = 120
    trust.is_trusted("198.51.100.7:5060")
    assert len(calls) == 2


# --- intercom.py --------------------------------------------------------------

def test_answer_after_is_capped():
    auto = classify_auto_answer("INVITE x SIP/2.0\r\nCall-Info: <sip:p>;answer-after=99999999999\r\n\r\n")
    assert auto.delay_s == MAX_DELAY_S and auto.kind is AutoKind.PAGE and not auto.secure


# --- config.py -------------------------------------------------------------------

@pytest.mark.parametrize("field,value", [
    ("server", "pbx.example.com>;evil"), ("extension", "101@evil.example"),
    ("display_name", 'Bob" <sip:999@evil>'), ("display_name", "Bob\r\nVia: x"),
    ("password", "secret\r\nX: y"), ("auth_username", "101 x"),
])
def test_account_rejects_injection(field, value):
    with pytest.raises(ConfigError):
        parse_config({"account": {"server": "pbx.example.com", "extension": "101", field: value}})


def test_phone_settings_checked():
    with pytest.raises(ConfigError):
        parse_config({"phone": {"intercom_prefix": "*8@evil"}})
    with pytest.raises(ConfigError):
        parse_config({"phone": {"trusted_hosts": ["not a host"]}})
    config = parse_config({"phone": {"trusted_hosts": ["192.0.2.11"]}})
    assert config.phone.pbx_only and config.phone.intercom_max_minutes == 10


def test_settings_round_trip_keeps_security_settings(tmp_path):
    from app.config import load_config, save_settings
    config = AppConfig(settings_path=tmp_path / "settings.toml")
    config.phone.pbx_only = False
    config.phone.trusted_hosts = ["192.0.2.11"]
    config.phone.intercom_max_minutes = 3
    save_settings(config)
    assert stat.S_IMODE(os.stat(config.settings_path).st_mode) == 0o600
    loaded = load_config(tmp_path / "config.toml")
    assert (loaded.phone.pbx_only, loaded.phone.trusted_hosts, loaded.phone.intercom_max_minutes) \
        == (False, ["192.0.2.11"], 3)


# --- directory.py -------------------------------------------------------------------

def test_directory_refuses_entities():
    bomb = ('<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "aaaa">]>'
            "<YealinkIPPhoneDirectory><DirectoryEntry><Name>&a;</Name>"
            "<Telephone>1</Telephone></DirectoryEntry></YealinkIPPhoneDirectory>")
    with pytest.raises(DirectoryError):
        parse_entries(bomb)


# --- paths.py ------------------------------------------------------------------------

def test_runtime_dir_refuses_foreign_symlink(tmp_path, monkeypatch):
    from app import paths
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    target = tmp_path / "elsewhere"
    target.mkdir()
    (tmp_path / "glitch-softphone").symlink_to(target)
    with pytest.raises(PermissionError):
        paths.runtime_dir()


def test_runtime_dir_private(tmp_path, monkeypatch):
    from app import paths
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    folder = paths.runtime_dir()
    assert stat.S_IMODE(os.stat(folder).st_mode) == 0o700


def test_alsa_refuses_unsafe_device_names():
    from app.config import AudioConfig
    from app.sip.audio import alsa_config_text
    with pytest.raises(ValueError):
        alsa_config_text(AudioConfig(speaker='x" }\npcm.evil { type hooks'))


# --- the phone service with a fake engine ---------------------------------------------

class FakeEngine:
    def __init__(self):
        self.answered, self.mutes, self.hangups, self.security = [], {}, [], None
        for name in ("on_incoming_call", "on_call_state", "on_media_state", "on_transfer_status",
                     "on_blf", "on_presence", "on_mwi"):
            setattr(self, name, None)

    def set_security(self, pbx_only, hosts): self.security = (pbx_only, hosts)
    def ring(self, call_id): pass
    def answer(self, call_id, on_ringer=False): self.answered.append(call_id)
    def set_mute(self, call_id, muted): self.mutes[call_id] = muted
    def hangup(self, call_id, code=0): self.hangups.append(call_id)
    def play_tone(self, *a, **k): pass
    def stop_tone(self): pass
    def poll(self): pass


@pytest.fixture
def service(qapp):
    from app.history import CallHistory
    from app.services.phone_service import PhoneService
    engine = FakeEngine()
    config = AppConfig()
    phone = PhoneService(config, CallHistory(":memory:"), engine=engine)
    return phone, engine


@pytest.fixture(scope="session")
def qapp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QCoreApplication
    return QCoreApplication.instance() or QCoreApplication([])


def _auto(kind, secure):
    from app.sip.intercom import AutoAnswer
    return AutoAnswer(kind, 0, secure)


def test_insecure_intercom_answers_muted(service):
    from app.sip.calls import Remote
    phone, engine = service
    seen = []
    phone.auto_answered.connect(seen.append)
    engine.on_incoming_call(7, Remote("Front", "100"), _auto(AutoKind.INTERCOM, secure=False))
    phone._finish_auto_answer(7)
    assert engine.answered == [7] and engine.mutes[7] is True
    assert seen and seen[0].muted


def test_secure_intercom_opens_mic_and_tells_ui(service):
    from app.sip.calls import Remote
    phone, engine = service
    seen = []
    phone.auto_answered.connect(seen.append)
    engine.on_incoming_call(8, Remote("Front", "100"), _auto(AutoKind.INTERCOM, secure=True))
    phone._finish_auto_answer(8)
    assert engine.answered == [8] and 8 not in engine.mutes
    assert seen and not seen[0].muted and seen[0].auto_secure


def test_long_intercom_is_hung_up(service):
    from app.sip.calls import Remote
    phone, engine = service
    engine.on_incoming_call(9, Remote("Front", "100"), _auto(AutoKind.INTERCOM, secure=True))
    phone._finish_auto_answer(9)
    phone._end_long_auto_call(9)
    assert engine.hangups == [9]


def test_bad_intercom_code_refused(service, tmp_path):
    phone, _ = service
    phone._config.settings_path = tmp_path / "settings.toml"
    with pytest.raises(ValueError):
        phone.set_paging("*8;evil", [])

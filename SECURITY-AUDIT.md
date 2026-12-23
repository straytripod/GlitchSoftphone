# Security audit: Glitch Softphone 0.1.4

December 2026. Covers everything under `app/`, plus packaging and docs. The
fixes are in version 0.1.5.

## Summary

| # | Severity | Finding | Status |
|---|----------|---------|--------|
| 1 | Critical | Anyone who could reach the SIP port could open the microphone with a forged intercom INVITE | Fixed |
| 2 | High | Calls, presence subscriptions, voicemail notices and call takeovers (Replaces) were accepted from any host | Fixed |
| 3 | High | A REFER sent to the phone made it dial any number without asking (toll fraud) | Fixed |
| 4 | High | SIP URI/header injection through dialed numbers, extension, server and display name | Fixed |
| 5 | Medium | With no `XDG_RUNTIME_DIR`, the ALSA config went to shared `/tmp`, so another local user could plant one (ALSA config can load plugins: code execution) | Fixed |
| 6 | Medium | Caller names and PBX text could be read as HTML in labels, tooltips and desktop notifications (spoofed UI) | Fixed |
| 7 | Medium | A huge `answer-after` value overflowed Qt's timer and crashed the app (remote DoS) | Fixed |
| 8 | Medium | The directory XML parser accepted DTDs (entity-expansion "billion laughs") | Fixed |
| 9 | Low | PBX downloads followed redirects to other hosts, accepted non-https URLs and had no size cap while downloading | Fixed |
| 10 | Low | The settings temp file was opened without `O_NOFOLLOW`; account fields weren't validated in the dialog, so a bad value could stop the next start | Fixed |
| 11 | Info | UDP (unencrypted) is still the default transport | Now warned in the status bar |
| 12 | Info | SIP password and agent PIN are stored in plain text in `settings.toml` (owner-only, 0600) | Open: move to the desktop keyring |
| 13 | Info | FusionPBX provisioning identifies the phone by MAC only, and the device file holds the SIP password | PBX-side: restrict provisioning |

## Details

### 1. Intercom hot microphone (critical)

PJSIP listens on a local port and accepted an INVITE from anyone. The app
auto-answered with the microphone open whenever the INVITE carried
`Call-Info: ...;answer-after=0;intercom`. Anyone on the LAN, or the
internet if the port was reachable, could listen in silently.

What the code does now:

- **Source check.** Auto-answer is honoured only when the INVITE comes from
  the PBX's address: what its host name resolves to, plus the address that
  answered our REGISTER (`app/sip/trust.py`). Anything else rings
  normally, or is refused when `pbx_only` is on.
- **TCP or TLS for an open microphone.** Over UDP a source address can be
  forged, so the microphone opens by itself only when the account uses TCP
  or TLS (connections, whose sender can't be faked from off the path). Over
  UDP an intercom is answered muted, and the user presses Unmute to talk
  back. When the account changes, the old account's transport is closed,
  so a UDP port left over from before can't pass for TLS.
- **Notice that can't be suppressed.** The alert tone always plays first.
  The window says "your microphone is ON". A critical desktop notification
  with **Mute** and **Hang up** buttons appears even when the app is hidden
  in the tray or notifications are turned off. The tray tooltip names who
  is on the intercom.
- **Limits.** Auto-answered calls are hung up after `intercom_max_minutes`
  (10 by default) and listed in History.

### 2. Requests from any host (high)

New setting `[phone] pbx_only = true` (the default). INVITEs, presence
SUBSCRIBEs, MWI NOTIFYs and INVITEs with Replaces from other addresses get
403 and are logged. Strangers can no longer watch when you're on the phone,
fake a voicemail lamp, or take over a call. Use `trusted_hosts` to add a
second PBX node or an SBC.

### 3. Incoming REFER (high)

PJSIP's default is to follow a REFER and place the call. Transfers in this
app are always made by the PBX for us, so incoming REFERs are now declined
(603) and logged.

### 4. URI injection (high)

Dialed numbers, BLF extensions, transfer targets and feature codes are
limited to `0-9 A-Z a-z * # + _ . -` before they go into a URI. The server
must be a host name or IP address, and the display name may not contain
quotes, `<`, `>`, backslashes or line breaks. These are checked when
settings load, in the Account dialog (Save is disabled with the reason
shown), and in the engine. Without this, a number like `100@attacker.example`
or a display name containing a quote could send a request somewhere else.

### 5–10. Other fixes

- Runtime files (ALSA config, notification icon) go to a private 0700
  folder. The folder is refused if it's a symlink or someone else owns it.
  Device names are checked again before they're written to the ALSA file.
- Network text is shown as plain text: labels use `Qt.PlainText`, tooltips
  are escaped, and notification bodies are HTML-escaped.
- `answer-after` is capped at 10 seconds.
- Directory XML with `<!DOCTYPE` or `<!ENTITY` is refused.
- PBX downloads: https only, same-origin redirects only, aborted past 2 MB.
- Settings are written with `O_NOFOLLOW`. The intercom code is validated
  before it's saved.

## Still open (recommended next)

1. **Offer to switch existing UDP accounts to TLS.** New accounts start on
   TLS + SRTP since 0.1.6 (see below). TCP or TLS is also what lets
   intercom open the microphone by itself.
2. **Store the SIP password and agent PIN in the Secret Service keyring**
   (GNOME Keyring / KWallet, via the `keyring` package or QtKeychain), with
   `settings.toml` only as a fallback.
3. **On FusionPBX:** limit provisioning by IP range or HTTP auth, keep the
   PIN or a caller condition on `*8`, and keep `*8` out of public contexts.
   See "Intercom privacy" in `docs/FUSIONPBX.md`.
4. Watch PJSIP security releases. The Flatpak pins 2.17 by checksum, so
   update the pin when a fix ships.
5. Optional: bind the SIP transport only to the interface that reaches the
   PBX, rather than all interfaces.

## Follow-up: forged requests over UDP (0.1.6)

Questions from the community about the PJSIP DNS advisory
(GHSA-pvmg-ph43-54r2) and forged requests led to a second look:

- **PJSIP DNS advisory:** not used. The app never gives PJSIP a DNS server
  list, so PJSIP's own resolver (where the bug is) stays off and the
  operating system's lookup is used. That is the workaround the advisory
  recommends. The packages will move to a fixed PJSIP once one is released.
- **INVITE from another address:** refused with 403 (`pbx_only`).
- **Forged caller ID:** shown as plain text, never trusted for anything.
  Checking it is the carrier's job (STIR/SHAKEN).
- **UDP INVITE faked to come from the PBX's address:** it could name any
  media address, so a forged "page" would have been auto-played. Now
  auto-answer also needs the SDP's audio addresses to be the PBX's;
  otherwise the call rings normally.
- **Presence SUBSCRIBE:** refused from everyone. FusionPBX learns the
  phone's status from its PUBLISH, and a SUBSCRIBE forged over UDP could
  have sent our status updates to someone else.
- **Floods of INVITEs:** a burst of about 35 INVITEs crashed 0.1.5 and
  earlier. PJSIP opens audio sockets for every INVITE before the app can
  refuse it, ran out of its 64 socket slots, and its debug build aborts on
  that check. 0.1.6 builds PJSIP in release mode (`PJ_DEBUG 0`: a failed
  check refuses that one call instead of stopping the app) with 256 slots;
  tested with bursts of hundreds of forged INVITEs. Refused requests are
  logged in full for the first 5 each minute, then counted in one summary
  line. A call still ringing after 3 minutes is ended, so forged calls
  can't hold the four call slots.
- **New accounts start on TLS + SRTP.** Choosing UDP or TCP shows a
  warning in the Account window: calls aren't encrypted, so anyone on the
  network can listen in, and on UDP requests can be faked to look like
  they came from the PBX. TLS closes all of the gaps above: a connection's
  sender can't be faked from off the path.

What UDP still allows: someone on the LAN who learns the phone's port can
still make it ring with a fake caller, or answer-muted-intercom it from the
PBX's address with the PBX's media address in the SDP (the audio then goes
to the PBX, which drops it). Use TLS.

## Can intercom be used for eavesdropping?

Intercom can't be made "legitimate" for listening in on someone who doesn't
know about it. Whether that's legal depends on local law: many places
require one or all parties to consent to recording or monitoring. Workplace
monitoring usually also needs written policy and notice. That's for the
business and its lawyer to decide, not the softphone.

What the software can do is make covert use hard and visible:

- **Authentication.** Only the PBX can trigger auto-answer, and only over
  TCP or TLS does the microphone open by itself.
- **Authorisation (on the PBX).** Limit who can dial the intercom code.
- **Notice.** A tone, a "microphone ON" banner, and a notification that
  can't be turned off.
- **Control.** The user can turn auto-answer off, mute, or hang up from the
  notification.
- **Limits and records.** Calls end after a set time and are listed in
  History.

Used this way, intercom works like a desk-phone intercom that everyone
knows about, not a hidden microphone.

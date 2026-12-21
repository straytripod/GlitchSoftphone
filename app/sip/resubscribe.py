"""When to retry a lamp or presence subscription the PBX ended. No pjsua2 here.

PJSIP retries an ended subscription by itself, but only every 5 minutes
(PJSUA_PRES_TIMER) for most reasons, and a lamp is wrong all that time. A
subscription can end because the PBX restarted, or because the colleague's
phone sent something we couldn't parse (Glitch 0.1.5 did, see
SipEngine.set_presence). So we retry sooner, backing off while it keeps
failing (even if each retry is briefly accepted), so a subscription that
never works costs no more SIP traffic than PJSIP's own retry: 30 s, 60 s,
120 s, then every 5 minutes. A random
spread stops all lamps retrying at once after a PBX restart.

PJSIP ignores a subscribe request while a subscription exists, so this and
PJSIP's own timer can't create duplicates.
"""

import random
import time

FIRST_DELAY_S = 30
MAX_DELAY_S = 300     # PJSIP's own retry interval: never slower than that
SPREAD = 0.2          # +/- 20 %
# A subscription that lasted this long counts as working again: the back-off
# starts over. Not on every ACTIVE: a colleague whose presence we can't parse
# gets ACTIVE, then breaks it again seconds later, which would otherwise keep
# us retrying every 30 s forever.
STABLE_S = 600


class Resubscriber:
    def __init__(self, clock=time.monotonic, rand=random.random):
        self._clock = clock
        self._rand = rand
        self._failures = {}   # key -> how many times in a row it ended
        self._due = {}        # key -> when to retry
        self._last_end = {}   # key -> when it last ended

    def ended(self, key) -> float:
        """The subscription `key` was terminated; returns the retry delay."""
        now = self._clock()
        if now - self._last_end.get(key, now - STABLE_S - 1) > STABLE_S:
            self._failures.pop(key, None)   # it worked for a good while
        self._last_end[key] = now
        failures = self._failures.get(key, 0)
        self._failures[key] = failures + 1
        delay = min(FIRST_DELAY_S * 2 ** failures, MAX_DELAY_S)
        delay *= 1 + SPREAD * (2 * self._rand() - 1)
        self._due[key] = now + delay
        return delay

    def working(self, key):
        """The subscription is active (PJSIP's own retry may have got there
        first): no retry needed. The back-off is kept; see STABLE_S."""
        self._due.pop(key, None)

    def take_due(self) -> list:
        """Keys whose retry time has come (each returned once)."""
        now = self._clock()
        due = [key for key, when in self._due.items() if when <= now]
        for key in due:
            del self._due[key]
        return due

    def forget(self, key=None):
        """Drop one key (lamp removed), or everything (account changed)."""
        for table in (self._failures, self._due, self._last_end):
            if key is None:
                table.clear()
            else:
                table.pop(key, None)

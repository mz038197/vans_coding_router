"""When the router ends a session whose sound it relays, and how long each step of the end can take.

A Voice Conversation (ADR 0118) is such a session. Each feature gives its own reasons for the end.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

IDLE_SECONDS = 3 * 60
LONGEST_SECONDS = 15 * 60
RECHECK_SECONDS = 15
# A check that takes longer counts as one without an answer.
CHECK_WAIT_SECONDS = 10
# One short failure of the database must not end the sessions of a whole class. After this many
# checks without an answer, the router does not know that the session is still allowed, and ends it.
UNANSWERED_CHECKS = 3
# An OpenAI that takes no more data cannot hold up the end for longer than this.
CLOSE_WAIT_SECONDS = 5
# A program that plays while it reads gets the reason of the end after the sound that is already on its
# way. The session at OpenAI has ended by then, so this wait costs nothing.
REASON_WAIT_SECONDS = 2 * 60
# A program that keeps up takes its last events in this time. After it, the waiting sound is dropped.
LAST_SOUND_SECONDS = 1


@dataclass(frozen=True)
class EndReasons:
    """What the program of one feature gets, for each case in which the router ends the session."""

    idle: Callable[[], Exception]
    too_long: Callable[[], Exception]
    too_slow: Callable[[], Exception]
    replaced: Callable[[], Exception]
    check_failed: Callable[[], Exception]
    class_ended: Callable[[], Exception]
    key_invalid: Callable[[], Exception]
    model_removed: Callable[[], Exception]

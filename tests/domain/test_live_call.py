from datetime import UTC, datetime, timedelta

import pytest

from src.domain.live_call import (
    LiveCall,
    LiveSeconds,
    answer_accepts_video,
    month_name,
    month_range,
    offer_has,
    running_seconds,
)

AUDIO = "v=0\r\ns=-\r\nt=0 0\r\nm=audio 9 UDP/TLS/RTP/SAVPF 111\r\na=sendrecv\r\n"
DATA = "m=application 9 UDP/DTLS/SCTP webrtc-datachannel\r\n"
START = datetime(2026, 12, 19, 4, 0, tzinfo=UTC)


def _video(port: int, direction: str) -> str:
    return f"m=video {port} UDP/TLS/RTP/SAVPF 102\r\na=rtpmap:102 H264/90000\r\na={direction}\r\n"


def _call(**fields) -> LiveCall:
    values = {
        "call_id": "c", "user_id": 1, "class_id": None, "session_id": None, "model": "openai@gpt-live-1.2",
        "upstream_session_id": "live_1", "key_env": "K", "video": False,
        "started_at": START, "last_heartbeat_at": START,
    }
    return LiveCall(**{**values, **fields})


@pytest.mark.parametrize(
    ("answer", "accepted"),
    [
        (AUDIO + _video(9, "recvonly") + DATA, True),
        (AUDIO + _video(9, "sendrecv"), True),
        (AUDIO + _video(0, "recvonly"), False),
        (AUDIO + _video(9, "inactive"), False),
        (AUDIO + _video(9, "sendonly"), False),
        (AUDIO + DATA, False),
        ("not an sdp", True),
        ("", True),
    ],
)
def test_the_answer_says_whether_the_call_can_send_video(answer, accepted):
    assert answer_accepts_video(answer) is accepted


def test_an_offer_needs_a_usable_audio_section():
    assert offer_has(AUDIO, "audio")
    assert offer_has(AUDIO.replace("\r\n", "\n"), "audio")
    assert not offer_has(_video(9, "sendonly"), "audio")
    assert not offer_has(AUDIO.replace("audio 9", "audio 0"), "audio")
    assert offer_has(AUDIO.replace("audio 9", "audio 0") + "a=bundle-only\r\n", "audio")


def test_ten_minutes_count_as_ten_or_fourteen_converted_minutes():
    assert LiveSeconds().plus(600, video=False).converted(1.4) / 60 == pytest.approx(10)
    assert LiveSeconds().plus(600, video=True).converted(1.4) / 60 == pytest.approx(14)


def test_an_estimate_runs_to_the_last_heartbeat_plus_45_seconds():
    assert _call(last_heartbeat_at=START + timedelta(seconds=60)).estimated_seconds() == 105
    assert _call().estimated_seconds() == 45


def test_a_running_call_counts_from_its_start_and_at_least_15_seconds():
    heartbeat = START + timedelta(seconds=90)
    assert running_seconds(START, heartbeat, START + timedelta(seconds=3)) == 15
    assert running_seconds(START, heartbeat, START + timedelta(seconds=100)) == 100
    # The router was away for an hour: only the time that the caller reported counts.
    assert running_seconds(START, heartbeat, START + timedelta(hours=1)) == 135


def test_the_month_follows_taiwan_time():
    last_moment = datetime(2026, 12, 31, 15, 59, 59, tzinfo=UTC)
    first_moment = datetime(2026, 12, 31, 16, 0, tzinfo=UTC)
    assert (month_name(last_moment), month_name(first_moment)) == ("2026-12", "2027-01")
    assert month_range(last_moment) == (datetime(2026, 11, 30, 16, tzinfo=UTC), first_moment)
    assert month_range(first_moment) == (first_moment, datetime(2027, 1, 31, 16, tzinfo=UTC))

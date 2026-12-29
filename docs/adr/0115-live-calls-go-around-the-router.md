# Live Calls go around the router, and Heartbeats and a monthly limit keep them in check

Status: proposed (VC-328). Amended by ADR 0121: a Model ID can be on more than one shelf.

A teaching companion (vans-buddy) needs a spoken conversation with OpenAI GPT-Live, with video when the person shows a camera or a screen. The audio and the video must go straight between the person's computer and OpenAI, because a relay through the router adds delay and cost. But the OpenAI key must stay in the router, the owner pays for every minute, and OpenAI bills by time and not by token. So the router must start a call that it cannot see, know when nobody uses it, and stop it when the money for the month is used.

## Decisions

- **A Live shelf**: Live is a model shelf (`liveShelf`, Portal: 即時對話（Live）) with the rules of the Speech shelf. A Model ID is on one shelf only. A Classroom API Key follows its sitting's document and Classroom Model Choice, and a Personal API Key follows its holder's Router Model Template. The shipped starter template and the existing sittings have no Live model. One rule is different: on the other shelves a checked model always goes to its provider (ADR 0027), but here the router refuses a checked model that is not an OpenAI model, because the handshake exists only for OpenAI.
- **No separate video switch**: a person who may use the model may also send video. The owner accepted the results: video costs 40% more, a student's face, room or screen can reach OpenAI, and nobody at the router can see that a camera is on. To stop video, a teacher unchecks the model, and audio stops too. The Portal says this at the shelf.
- **The router does only the handshake**: the caller sends a WebRTC offer, the router forwards it unchanged with its own key, and the caller gets the answer. The router fixes three settings: the caller runs the delegated work (`delegation: client`), OpenAI does not store the session (`store: false`), and there is no standby. The caller's data channel can add text, mute the microphone and close the session. It cannot change the session.
- **Heartbeats**: the caller sends a Heartbeat every 15 seconds. Each Heartbeat checks the key and the shelf again. The router checks every 5 seconds and ends a call after 45 seconds without one. The calls are rows in the database, so a restart does not lose them. After a restart, each call gets 45 seconds to send one again.
- **No fixed limit for one call**: a call with Heartbeats goes on until the minutes of the month are used. A lesson has no natural length, and the Heartbeats already find a call that nobody uses.
- **One way to end a call**: the router joins the session over its sideband WebSocket with the key that started it, sends `session.close`, reads the official seconds and the reason from `session.closed`, and leaves. It drops every other event unread, because the sideband also carries copies of the audio and the images. The database keeps only the name of the key's environment variable. A failed end is tried again with longer waits until OpenAI confirms it. After 5 minutes the router logs one error, which reaches the owner as a Signal.
- **Converted minutes**: one minute of an audio call counts as 1 minute. One minute of a call that can send video counts as 1.4 minutes, sent or not (US$0.07 ÷ US$0.05 a minute). The SDP answer says if a call can send video. If the offer has video, an answer that the router cannot read counts as video. A call with an audio-only offer always counts as audio. OpenAI gives only the total seconds, and a caller could report less video than it sent, so the router does not try to measure video.
- **Two monthly limits**: one for each person, over all sittings and the Personal API Key, and one for the whole site. Calls in progress count. A month is a Taiwan calendar month, and a call belongs to the month of its start. A call needs at least 15 seconds of time left, because OpenAI bills 15 seconds at the start. The limits have no default. While one is not set, Live is off.
- **An estimate when OpenAI does not answer**: when the official seconds cannot be read, the router records the time to the last Heartbeat plus 45 seconds, at least 15 seconds, and marks the row as an estimate.
- **One call for each person**: a new call ends the old one first. The companion offers video in every call and sends it only when the teacher picks a screen or a camera. When the SDP answer accepts video, the call counts at 1.4, also when it sends none. To allow the same talk time as before, the owner raises the two monthly limits to about 1.4 times. The most that a month can cost rises by the same factor.
- **A key of its own**: Live uses `OPENAI_LIVE_API_KEY`, outside the key pool. The owner can set a hard spending limit on that key, and it does not stop the other features.
- **Nothing of the conversation is kept**: the router does not store or log audio, video, transcripts, `instructions`, `input` or SDP, and a Live Call has no Prompt Log. Each start adds one Token Usage record with no tokens, as Web Search does. When an admin deletes a person's records, the rows lose the person but keep the seconds, so the site limit stays right.

## Considered Options

- **Relay the media through the router**, as Realtime Transcription does: rejected. It adds delay to a conversation, and one machine would carry the video of a whole class.
- **Give the caller a short-lived OpenAI key**: rejected. The router would not know the session that it must end, or choose its settings.
- **Keep the sideband open during the call**: rejected. It would show the exact time and end, but the router would receive a copy of all the audio and images for the whole call.
- **End a call with `/hangup`**: rejected. The OpenAI reference describes it only for SIP calls.
- **A fixed limit for one call**: rejected by the owner. It stops real lessons, and the monthly limit already bounds the cost.
- **A video switch for each class**: rejected by the owner for now. Access to the model gives access to video.
- **Count only the minutes with real video**: rejected. OpenAI does not report them, and the caller's word is not enough for a bill.

## Consequences

- Audio and video of students go to OpenAI. By default, OpenAI keeps abuse-monitoring logs for up to 30 days, and these can hold the audio and images. The owner accepted this on 2026-12-19.
- If the caller and the router fail at the same time, a call can run longer than anyone wants. OpenAI's documents give no limit for a WebRTC call that the router can depend on. The owner accepted this risk on 2026-12-19. The hard limit on the key is the last stop.
- OpenAI's documents do not say what the sideband answers for a session that has already ended. The router reads 404 and 410 as "ended" and records an estimate. A key of another OpenAI project could give the same answer for a session that still runs, so the owner changes the key only when no call runs.
- If OpenAI does not confirm the end of an old call within 5 seconds, the new call starts and the router goes on with the old end in the background. For a short time, both can cost money.
- The limits hold only because the router runs as one process. The start count for each minute, the one-call rule, and the time held for starts in progress live in its memory.

# Realtime Translation goes through the router, and the router estimates its cost from the sound

Status: accepted (VC-514). On 2026-12-25 the owner agreed to seven points: the longest time, the end without new text, no monthly limit, one translation for each person, English as the default language, the usage column, and the text that the router keeps. Later on the same day, the owner agreed to one more: 15 minutes of sound also end a translation. Then the owner agreed that the estimated cost includes the text of the original words (VC-554).

A person speaks one language and hears another one at once, with `gpt-realtime-translate`. OpenAI has a separate address for it, bills it by the length of the sound (US$0.034 a minute), and sends no event with the usage. The program must send sound all the time, also when nobody speaks. So a forgotten microphone can continue to cost money, and the router must stop it and count it.

## Decisions

- **The router relays the sound**, as for a Voice Conversation (ADR 0118): the program opens a WebSocket to `/v1/realtime/translations?model=<Model ID>` and uses the OpenAI Realtime Translation events.
- **A shelf of its own**: `realtimeTranslationShelf` (Portal: 即時口譯) follows the rules of the Speech shelf. The shipped starter template and the existing sittings have no model on it. Only this address gives a Realtime Translation, and it gives nothing else. For now only an OpenAI model can translate: `vcr-auto` skips a checked model of another provider, and the router refuses such a model when a program names it or when `vcr-auto` finds no other.
- **A translation ends by itself**: after 3 minutes without new translated text, and after 15 minutes on the clock or 15 minutes of sound, whichever comes first. The sound is what the router sends to OpenAI, with silence. The router does not send the sound that would go over the limit. The person can connect again. The sound that the program sends is not a sign of use, because a forgotten microphone sends silence.
- **One translation for each person**: a new one ends the old one as soon as OpenAI takes the new one. A new one that the router already sees as over by then, because its program left or the router ended it, does not end the old one. A translation does not end a Voice Conversation, and a Voice Conversation does not end it. One translation has one target language, so two people who interpret for each other in both directions are not supported for now.
- **English is the default target language**: the router sets it at the start of each translation, before any event of the program. The program can change the language at any time in the translation.
- **The router checks again every 15 seconds**: an ended sitting, an invalid key or an unchecked model ends the translation. The rules for checks that fail and for a program that reads slowly are those of a Voice Conversation. When a rule in this list ends a translation, the router sends the reason in Traditional Chinese, and then closes the connection. After an unexpected error in the router, the text is only `Internal server error`. A program that does not read gets no reason.
- **No monthly limit for now**: as for Voice Conversations, the router records the usage, so that a later limit has data.
- **The cost is an estimate from the sound**: the router counts the length of the sound that it sends to OpenAI, with silence, and multiplies it by a price for each minute in its configuration. The sound that it sends while the text of the original words is on also costs the price of `gpt-realtime-whisper`, from the same configuration. The router stores the length and the cost in the database, and updates them during the translation. A model with no price still works, and its cost is unknown. When only the original words have no price, the cost of a translation that used them is unknown too. The usage table of a Class in the Portal gets a column 即時口譯 with the minutes and the estimated cost in US dollars. A translation adds one Token Usage record with no tokens.
- **Text is kept, sound is not**: a translation is one Prompt Log under the existing rules, with a Resource Type of its own (Portal: 即時口譯). It holds the translated text, if there is any. It holds the text of the original words only when the program turns on that text, which is off by default. Without it, a short Traditional Chinese stand-in takes its place.
- **The shared OpenAI keys**: a translation takes its key from the OpenAI key pool, as a Voice Conversation does.

## Considered Options

- **30 or 60 minutes for one translation** (about US$1 or US$2): rejected. It fits a whole talk, but a forgotten translation with sound in the room costs more.
- **A limit only on the clock**: rejected. OpenAI bills the length of the sound, and a program can send recorded sound faster than a person speaks. It could then cost much more than 15 minutes.
- **A monthly limit**: not now. The limits on time and sound hold down the cost of each translation.
- **One limit together with Voice Conversations**: rejected. A person could then not use both at the same time.
- **Two translations for each person, for both directions**: not now. It doubles the cost for each person.
- **Refuse a program that names no target language**: rejected. OpenAI's documents give no default, and English fits the most common use. In the test, OpenAI itself started with Spanish.
- **One usage column together with Voice Conversations**: rejected. The teacher could not see which feature costs money.
- **Always keep the original words**: rejected. OpenAI's documents do not say if that text costs more, and the test showed that it does.

## Consequences

- The sound of one translation costs a maximum of about US$0.51, without the text of the original words. With that text on all the time, the maximum is about US$0.77. One full translation for each person in a class of 30 costs about US$15, or about US$23 with that text. A person can connect again, so the total has no limit.
- A person who speaks the target language for 3 minutes can lose the connection. OpenAI's documents say that there may then be no translated sound. In a test on 2026-12-25, English into English gave no text, and only silence.
- Silence costs as much as speech. OpenAI's documents do not say this. In the test, 60 seconds of silence raised OpenAI's bill by about US$0.03, as the router estimated.
- The text of the original words costs extra: US$0.017 a minute on OpenAI's page of `gpt-realtime-whisper`, and about the same in the test. The estimate includes it. A new setting counts from the event of the program, before OpenAI answers. When OpenAI refuses that event, the setting before it counts again. The sound between an event and an `error` of OpenAI can be counted wrong. After an `error` about another event, the count can be wrong until OpenAI answers each `session.update` that waits for an answer. OpenAI's bill is the final one.
- A program that sends recorded sound faster than a person speaks reaches the end in less than 15 minutes on the clock.
- A translation into Chinese was in simplified characters in the test, and OpenAI refuses `zh-TW` and `zh-Hant`. The router does not convert the text.
- The last sound before the end can be counted although OpenAI did not get it, or not counted although OpenAI got it.
- The person cannot choose the voice. It follows the voice of the speaker.
- The voices of students go to OpenAI.
- The one-translation rule holds only because the router runs as one process.

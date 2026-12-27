# A failed text stream is an error, except for Copilot

A chat completion or a Responses stream that fails after the router accepts the call gives the program an error. A failure before the router sends HTTP 200 has the same status code and OpenAI error body as a call that is not a stream. To make this possible, the router holds comments and the events that only start a reply, until the first output of the model. When such an event arrives 20 seconds or more after the start, the router sends HTTP 200 and the held events. A failure after the router sends HTTP 200 ends the stream with an error event. A provider can also answer HTTP 200 and then send an error as an event of the stream. The router handles that event as a failure of the same call.

VS Code Copilot Chat is the exception. It gets HTTP 200 and the reason as a reply, because it can show "Response contained no choices" when a stream has no completion. A failure event that an OpenAI-compatible provider sends inside a Responses stream goes to Copilot as a failure event, not as a reply. The router knows Copilot by a `User-Agent` that starts with `GitHubCopilotChat/`.

Before this, every program got most stream failures as a reply. VCStage could not see that a model refused an image, so it could not explain the reason or give the text and the image back.

## Considered Options

- **An error status for every program, with Copilot**: rejected. The reason is easy to read in Copilot now, and this change does not need to touch it.
- **A mark inside the reply**: rejected. Each program needs new code to find the mark. With Agent Builder, the router does not control what reaches VCStage.
- **A setting or a header that a program sends to get errors**: rejected. The OpenAI libraries already raise a normal error, with no new setting.

## Consequences

- If Copilot changes its `User-Agent`, it gets errors as the other programs do.
- The OpenAI libraries send a call again after some error statuses. Before this, they did not see most stream failures.
- For a program that gets errors, a stream that fails stores no Prompt Log and no Token Usage, also when a part of the reply was sent. A Selector Usage of that call stays.

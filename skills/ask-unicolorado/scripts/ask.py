#!/usr/bin/env python3
"""Ask UniColorado one question and print the answer.

Calls the public assistant at https://unicolorado.com/api/ask (the same one
behind the chat on unicolorado.com) and reads its server-sent-event stream.
Standard library only.

  python3 ask.py "Do you install Mitsubishi heat pumps in Lakewood?"
  python3 ask.py "And the rebates for that?" --conversation <id from last run>
  python3 ask.py "Explain my options" --estimate-link "<the homeowner's own estimate link>"

Exit codes: 0 answered, 1 request or network error, 2 rate limited or
assistant off (wait, or give the homeowner the phone number).
"""

import argparse
import http.client
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

ENDPOINT = "https://unicolorado.com/api/ask"
SITE = "https://unicolorado.com"
DISTINCT_ID = "agent-skill-ask-unicolorado"
USER_AGENT = "ask-unicolorado-skill/1.0"
MAX_MESSAGE_CHARS = 4000


def estimate_token(link: str) -> str:
    """Accept a full estimate link (…?t=TOKEN) or a bare token."""
    link = link.strip()
    if "://" in link or link.startswith("/"):
        query = urllib.parse.urlparse(link).query
        values = urllib.parse.parse_qs(query, keep_blank_values=True).get("t", [])
        if len(values) != 1:
            raise ValueError("Estimate link must contain exactly one t parameter")
        link = values[0].strip()
    if not link:
        raise ValueError("Estimate token is empty")
    return link


def absolute(href: str) -> str:
    return href if not href.startswith("/") else SITE + href


def read_stream(resp):
    """Yield (event, data) pairs from an SSE response."""
    event, data = None, []
    for raw in resp:
        line = raw.decode("utf-8").rstrip("\r\n")
        if line == "":
            if event is not None:
                payload = json.loads("\n".join(data)) if data else {}
                if not isinstance(payload, dict):
                    raise ValueError("Invalid event data")
                yield event, payload
            event, data = None, []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].strip())


def request_failure(args, message, status=None, retry=None) -> int:
    """Return one machine-readable failure without echoing server bodies or links."""
    delay = int(retry) if retry and retry.isascii() and retry.isdigit() and len(retry) <= 10 else None
    if args.json:
        print(json.dumps({
            "answer": "", "error": message, "conversationId": args.conversation,
            "estimateLinkState": None, "toolsUsed": [], "actions": [], "followups": [],
            "httpStatus": status, "retryAfterSeconds": delay,
        }, indent=2))
    else:
        code = f" {status}" if status else ""
        detail = f" (retry after {delay}s)" if delay is not None else ""
        print(f"error{code}{detail}: {message}", file=sys.stderr)
    return 2 if status in (429, 503) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("message", help="the homeowner's question, in their words")
    parser.add_argument("--conversation", help="conversationId from the previous turn")
    parser.add_argument(
        "--estimate-link",
        help="the homeowner's own UniColorado estimate link or token (first turn only)",
    )
    parser.add_argument("--json", action="store_true", help="print one JSON object")
    args = parser.parse_args()

    body = {"message": args.message[:MAX_MESSAGE_CHARS], "distinctId": DISTINCT_ID}
    if args.conversation:
        body["conversationId"] = args.conversation
    if args.estimate_link is not None:
        if args.conversation:
            return request_failure(args, "Start a new conversation for an estimate link. Omit --conversation.")
        try:
            body["t"] = estimate_token(args.estimate_link)
        except ValueError as err:
            return request_failure(args, str(err))

    req = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": USER_AGENT,
        },
    )

    try:
        resp = urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as err:
        with err:
            message = {
                400: "Invalid request or missing question",
                413: "Request too large",
                429: "Rate limit exceeded",
                503: "Assistant unavailable",
            }.get(err.code, "Request failed")
            return request_failure(args, message, err.code, (err.headers or {}).get("Retry-After"))
    except (OSError, http.client.HTTPException):
        return request_failure(args, f"Could not reach {ENDPOINT}")

    answer, done, error, conversation = "", None, None, args.conversation
    try:
        with resp:
            for event, data in read_stream(resp):
                if event == "status":
                    conversation = data.get("conversationId", conversation)
                elif event == "delta":
                    if not isinstance(data.get("t"), str):
                        raise ValueError("Invalid answer fragment")
                    answer += data["t"]
                elif event == "reset":
                    answer = ""
                elif event == "done":
                    done = data
                    conversation = data.get("conversationId", conversation)
                    break
                elif event == "error":
                    error = data.get("message") or "Unknown assistant error"
                    break
    except (OSError, http.client.HTTPException, ValueError):
        error = "Interrupted or malformed answer stream"

    # A 200 status confirms only that streaming started. Never hand a
    # partial price or an answer missing eligibility conditions to an agent.
    if done is None or not answer.strip():
        error = error or "No complete answer received"
        answer, done = "", None

    actions = [
        {"label": a.get("label"), "url": absolute(a.get("href", ""))}
        for a in (done or {}).get("actions", [])
    ]
    result = {
        "answer": answer.strip(),
        "conversationId": conversation,
        "estimateLinkState": (done or {}).get("estimateLinkState"),
        "toolsUsed": (done or {}).get("tools", []),
        "actions": actions,
        "followups": (done or {}).get("followups", []),
        "error": error,
    }

    if args.json:
        print(json.dumps(result, indent=2))
    else:
        if result["answer"]:
            print(result["answer"])
        if error:
            print(f"\n[assistant error] {error}", file=sys.stderr)
        print(f"\nconversationId: {conversation}")
        if result["estimateLinkState"] not in (None, "absent"):
            print(f"estimate link: {result['estimateLinkState']}")
        for a in actions:
            print(f"action: {a['label']} -> {a['url']}")
        for f in result["followups"]:
            print(f"suggested follow-up: {f}")

    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())

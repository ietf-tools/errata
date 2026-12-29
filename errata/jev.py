# Copyright The IETF Trust 2026, All Rights Reserved
"""Jev (TypeSafe AI) as a spam classifier: a report in, probabilities out.

No Django imports. Jev is a hosted service, so the whole of what leaves the errata
app is built here, in one place. It is only what the site shows publicly once a
report is accepted, and never the submitter's name or email address.

Follows ietf-tools/reef's moderation/jev.py.
"""

import json
import urllib.request

ENDPOINT = "https://api.typesafe.ai/v1/systemone"

# Pinned rather than an alias such as jev-latest, which would change the answers
# under MEANINGFUL_THRESHOLD.
MODEL = "jev-1.16.0"

# The identifier answers are stored under. Change it when QUESTIONS change too, so
# that answers to different questions are never compared.
CLASSIFIER = f"jev:{MODEL}:1"

# A report whose "meaningful" answer is below this is likely spam. Chosen on
# reports from October to December 2026: it caught 37 of 38 spam reports and none
# of 176 accepted ones, the lowest of which scored 0.56. It belongs with MODEL and
# the wording of the question. Measure again before changing either.
MEANINGFUL_THRESHOLD = 0.5

# Only "meaningful" decides anything. The RPC sees all the answers.
QUESTIONS = {
    "meaningful": (
        "Is this report meaningful writing about a technical document, rather than "
        "gibberish, a test entry, or text unrelated to the RFC?"
    ),
    "related": (
        "Is the corrected text a revision of the original text, about the same subject?"
    ),
    "mistaken": (
        "Does this report look like it was entered by someone who does not know what "
        "this form is for, such as a request for help, a greeting, or personal "
        "details?"
    ),
}

# Per field. Keeps a report inside the model's limit of 32k tokens a question even
# when nearly every character is a token.
MAX_FIELD_CHARS = 8_000

TIMEOUT_SECONDS = 20


def build_state(rfc_number, rfc_title, section, orig_text, corrected_text, notes):
    """Everything about a report that is sent to Jev."""
    return {
        "rfc": f"RFC {rfc_number}",
        "rfc_title": rfc_title,
        "section": section[:MAX_FIELD_CHARS],
        "original_text": orig_text[:MAX_FIELD_CHARS],
        "corrected_text": corrected_text[:MAX_FIELD_CHARS],
        "notes": notes[:MAX_FIELD_CHARS],
    }


def ask(state, api_key):
    """Return the probability, 0 to 1, that the answer to each question is yes.

    Raises urllib.error.URLError, HTTPError included, if the service cannot be
    reached or refuses, and ValueError if it answers in a shape this does not
    expect. An unexpected answer must not be recorded as a clean one.
    """
    body = json.dumps(
        {
            "model": MODEL,
            "state": state,
            "questions": {
                name: {"type": "noul", "instructions": instructions}
                for name, instructions in QUESTIONS.items()
            },
        }
    ).encode()
    request = urllib.request.Request(
        ENDPOINT,
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        payload = json.load(response)
    try:
        answers = {name: payload["answers"][name]["noul"] for name in QUESTIONS}
    except (KeyError, TypeError) as exc:
        raise ValueError("Jev answered in an unexpected shape") from exc
    for answer in answers.values():
        if (
            isinstance(answer, bool)
            or not isinstance(answer, int | float)
            or not 0 <= answer <= 1
        ):
            raise ValueError("Jev gave a probability outside 0 to 1")
    return {name: float(answer) for name, answer in answers.items()}

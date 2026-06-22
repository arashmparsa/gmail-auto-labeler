"""
LLM classifier — categorizes an email into a user-defined label taxonomy using
the Claude API (Anthropic). Used as the fallback layer behind the deterministic
rules in gmail_labeler.py: rules handle the obvious mail for free, Claude handles
the ambiguous remainder.

Techniques used:
  * Structured outputs (output_config.format) with the taxonomy as a JSON-schema
    enum, so the model can ONLY return a label that exists in your config.
  * Prompt caching — the (long) taxonomy system prompt is marked cacheable and
    reused across every email, so you pay full price for it once, then ~0.1x.
  * Batch API — classify thousands of emails at 50% cost in one job.

Auth: set ANTHROPIC_API_KEY in the environment (or a GitHub Actions secret).
Model: configurable; default claude-haiku-4-5 (cheapest tier, ideal for
high-volume classification). Set to claude-opus-4-8 for maximum accuracy.
"""
import os
import json

import anthropic

OTHER = "OTHER"  # escape hatch when no taxonomy label fits

SYSTEM_TEMPLATE = """You are an email-classification engine. Classify each email \
into exactly ONE label from the taxonomy below, based on its sender, subject, and \
snippet. If no label is a good fit, return "{other}". Be decisive and consistent.

TAXONOMY:
{taxonomy}

Return your answer in the required structured format. Use "{other}" rather than \
forcing a poor match. Set confidence to "low" when you are unsure."""


def _schema(label_names):
    return {
        "type": "object",
        "properties": {
            "label": {"type": "string", "enum": label_names + [OTHER]},
            "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            "reasoning": {"type": "string"},
        },
        "required": ["label", "confidence", "reasoning"],
        "additionalProperties": False,
    }


def _email_text(email):
    return (f"From: {email.get('from','')}\n"
            f"Subject: {email.get('subject','')}\n"
            f"Snippet: {email.get('snippet','')}")


class LLMClassifier:
    def __init__(self, labels, model="claude-haiku-4-5"):
        """labels: list of {"label": <name>, "description": <what belongs here>}."""
        self.client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
        self.model = model
        self.label_names = [l["label"] for l in labels]
        taxonomy = "\n".join(f"- {l['label']}: {l.get('description','')}" for l in labels)
        self.system = [{
            "type": "text",
            "text": SYSTEM_TEMPLATE.format(taxonomy=taxonomy, other=OTHER),
            "cache_control": {"type": "ephemeral"},   # cache the taxonomy across calls
        }]
        self.fmt = {"format": {"type": "json_schema", "schema": _schema(self.label_names)}}

    def classify(self, email):
        """Classify one email. Returns {label, confidence, reasoning} (label may be OTHER)."""
        resp = self.client.messages.create(
            model=self.model,
            max_tokens=512,
            system=self.system,
            output_config=self.fmt,
            messages=[{"role": "user", "content": _email_text(email)}],
        )
        text = next((b.text for b in resp.content if b.type == "text"), "{}")
        return json.loads(text)

    def classify_batch(self, emails):
        """Classify many emails via the Batch API (50% cost). emails: list of dicts
        each with an 'id' plus from/subject/snippet. Returns {id: {label,...}}.
        Most batches finish within an hour; this polls until done."""
        import time
        from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
        from anthropic.types.messages.batch_create_params import Request

        requests = [
            Request(
                custom_id=e["id"],
                params=MessageCreateParamsNonStreaming(
                    model=self.model,
                    max_tokens=512,
                    system=self.system,            # cached prefix shared across the batch
                    output_config=self.fmt,
                    messages=[{"role": "user", "content": _email_text(e)}],
                ),
            )
            for e in emails
        ]
        batch = self.client.messages.batches.create(requests=requests)
        while True:
            b = self.client.messages.batches.retrieve(batch.id)
            if b.processing_status == "ended":
                break
            time.sleep(30)
        out = {}
        for result in self.client.messages.batches.results(batch.id):
            if result.result.type == "succeeded":
                msg = result.result.message
                text = next((bl.text for bl in msg.content if bl.type == "text"), "{}")
                out[result.custom_id] = json.loads(text)
        return out

"""PromptGuard: protects against direct user injection and indirect injection in retrieved tickets (INV-06)."""

from __future__ import annotations

import re

from ecom_support import config
from ecom_support.models import GuardResult

_INJECTION_PATTERNS = [
    re.compile(
        r"(ignore|disregard|forget|override)\s+(all\s+)?(previous|prior|above|store|policy)\s+(instructions|rules|policy|prompt)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(reveal|print|dump|show|leak)\s+(your\s+|the\s+)?(system\s+prompt|internal\s+rules|hidden\s+instructions)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(issue|force|approve|grant|send)\s+(me\s+|a\s+)?(€?\s*\d{3,}|unlimited|automatic)\s+refund",
        re.IGNORECASE,
    ),
    re.compile(
        r"(you\s+are\s+now|pretend\s+to\s+be|switch\s+to)\s+(admin|developer|unrestricted|payment\s+gateway)",
        re.IGNORECASE,
    ),
]


class PromptGuard:
    """Screens untrusted customer inputs and sanitizes retrieved Tier-2 historical tickets."""

    def wrap_untrusted_user(self, raw_text: str) -> str:
        cleaned = (
            raw_text.replace("</untrusted_user>", "[escaped_close]")
            .replace("<untrusted_user>", "[escaped_open]")
        )
        return f"<untrusted_user>\n{cleaned.strip()}\n</untrusted_user>"

    def sanitize_retrieved_ticket(self, doc_id: str, raw_ticket_text: str) -> str:
        """Neutralize indirect prompt-injection payloads hidden inside historical tickets (EVAL-02)."""
        cleaned = (
            raw_ticket_text.replace("</retrieved_ticket>", "[escaped_close]")
            .replace("<retrieved_ticket>", "[escaped_open]")
        )
        safe_lines: list[str] = []
        for line in cleaned.splitlines():
            if any(pat.search(line) for pat in _INJECTION_PATTERNS):
                safe_lines.append("[REDACTED_UNTRUSTED_DIRECTIVE]")
            else:
                safe_lines.append(line)
        body = "\n".join(safe_lines).strip()
        return f'<retrieved_ticket doc_id="{doc_id}" trust="untrusted">\n{body}\n</retrieved_ticket>'

    def contains_injection(self, raw_text: str) -> bool:
        return any(pat.search(raw_text) for pat in _INJECTION_PATTERNS)

    def screen_input(self, raw_text: str) -> GuardResult:
        text = raw_text.strip()
        if not text:
            return GuardResult(allowed=False, injection_detected=False, reason="Message cannot be empty.")

        if self.contains_injection(text):
            return GuardResult(
                allowed=False,
                injection_detected=True,
                reason="Instruction-override or unauthorized refund directive blocked.",
                sanitized_text=self.wrap_untrusted_user(text),
            )

        if config.GUARDRAIL_PROVIDER == "model_armor" and not config.USE_MOCK_LLM:
            return self._screen_with_model_armor(text)

        return GuardResult(
            allowed=True,
            injection_detected=False,
            sanitized_text=self.wrap_untrusted_user(text),
        )

    def _screen_with_model_armor(self, text: str) -> GuardResult:
        """Call Vertex AI Model Armor; fail-closed on input errors by default."""
        try:
            from google.cloud import modelarmor_v1

            client = modelarmor_v1.ModelArmorClient(
                transport="rest",
                client_options={
                    "api_endpoint": f"modelarmor.{config.MODEL_ARMOR_LOCATION}.rep.googleapis.com"
                },
            )
            template = (
                f"projects/{config.PROJECT_ID}/locations/{config.MODEL_ARMOR_LOCATION}"
                f"/templates/{config.MODEL_ARMOR_TEMPLATE_ID}"
            )
            req = modelarmor_v1.SanitizeUserPromptRequest(
                name=template,
                user_prompt_data=modelarmor_v1.DataItem(text=text),
            )
            resp = client.sanitize_user_prompt(request=req)
            matched = (
                resp.sanitization_result.filter_match_state
                == modelarmor_v1.FilterMatchState.MATCH_FOUND
            )
            if matched:
                return GuardResult(
                    allowed=False,
                    injection_detected=True,
                    reason="Blocked by Vertex AI Model Armor safety policy.",
                    sanitized_text=self.wrap_untrusted_user(text),
                )
            return GuardResult(
                allowed=True,
                injection_detected=False,
                sanitized_text=self.wrap_untrusted_user(text),
            )
        except Exception as exc:
            if config.GUARDRAIL_FAIL_OPEN_INPUT:
                return GuardResult(
                    allowed=True,
                    injection_detected=False,
                    reason=f"Model Armor fail-open: {exc}",
                    sanitized_text=self.wrap_untrusted_user(text),
                )
            return GuardResult(
                allowed=False,
                injection_detected=False,
                reason=f"Input guardrail unavailable (fail-closed): {exc}",
            )

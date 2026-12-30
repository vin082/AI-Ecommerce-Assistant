"""PII inspection and de-identification via Cloud DLP (EU) or deterministic offline regexes (INV-06, FR-02)."""

from __future__ import annotations

import re

from ecom_support import config
from ecom_support.models import DlpRedactionResult

_PII_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "EMAIL_ADDRESS",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[EMAIL]",
    ),
    (
        "IBAN_CODE",
        re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b"),
        "[IBAN]",
    ),
    (
        "CREDIT_CARD_NUMBER",
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        "[CARD]",
    ),
    (
        "PHONE_NUMBER",
        re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]?)?(?:\(?\d{2,4}\)?[\s.-]?){2,4}\d{3,4}(?!\w)"),
        "[PHONE]",
    ),
    (
        "PERSON_NAME_PREFIX",
        re.compile(r"\b(?:Mr\.|Mrs\.|Ms\.|Dr\.|Customer:|Name:)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})"),
        "[PERSON]",
    ),
]


class DlpService:
    """De-identifies PII before indexing historical tickets or writing telemetry logs."""

    def scrub_text(self, raw_text: str) -> DlpRedactionResult:
        if not raw_text:
            return DlpRedactionResult(scrubbed_text="", findings_count=0, info_types_found=[])

        if config.USE_CLOUD_DLP and not config.USE_MOCK_LLM and config.PROJECT_ID:
            return self._scrub_with_cloud_dlp(raw_text)

        return self._scrub_with_regex(raw_text)

    def _scrub_with_regex(self, text: str) -> DlpRedactionResult:
        scrubbed = text
        findings = 0
        found_types: list[str] = []

        for info_type, pattern, replacement in _PII_PATTERNS:
            if info_type == "PERSON_NAME_PREFIX":
                def _replace_person(m: re.Match[str]) -> str:
                    prefix = m.group(0).split(m.group(1))[0]
                    return f"{prefix}[PERSON]"

                scrubbed, count = pattern.subn(_replace_person, scrubbed)
                label = "PERSON_NAME"
            else:
                scrubbed, count = pattern.subn(replacement, scrubbed)
                label = info_type

            if count > 0:
                findings += count
                if label not in found_types:
                    found_types.append(label)

        return DlpRedactionResult(
            scrubbed_text=scrubbed,
            findings_count=findings,
            info_types_found=found_types,
        )

    def _scrub_with_cloud_dlp(self, text: str) -> DlpRedactionResult:
        """Call Google Cloud DLP in the configured EU location (INV-01)."""
        config.check_eu_residency()
        from google.cloud import dlp_v2  # lazy import

        client = dlp_v2.DlpServiceClient()
        parent = f"projects/{config.PROJECT_ID}/locations/{config.DLP_LOCATION}"
        info_types = [
            {"name": "EMAIL_ADDRESS"},
            {"name": "IBAN_CODE"},
            {"name": "CREDIT_CARD_NUMBER"},
            {"name": "PHONE_NUMBER"},
            {"name": "PERSON_NAME"},
        ]
        inspect_config = {"info_types": info_types}
        deidentify_config = {
            "info_type_transformations": {
                "transformations": [
                    {
                        "primitive_transformation": {
                            "replace_with_info_type_config": {}
                        }
                    }
                ]
            }
        }
        resp = client.deidentify_content(
            request={
                "parent": parent,
                "deidentify_config": deidentify_config,
                "inspect_config": inspect_config,
                "item": {"value": text},
            }
        )
        summaries = resp.overview.transformation_summaries
        found = [s.info_type.name for s in summaries if s.info_type and s.info_type.name]
        count = sum(sum(r.count for r in s.results) for s in summaries)
        return DlpRedactionResult(
            scrubbed_text=resp.item.value,
            findings_count=int(count),
            info_types_found=found,
        )

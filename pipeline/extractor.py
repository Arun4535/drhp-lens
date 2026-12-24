import json
import os
import re
import sys
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI, APIError, RateLimitError
from pydantic import ValidationError

from pipeline.pdf_slicer import slice_drhp
from pipeline.schema import DRHPReport
from datetime import datetime, timezone


load_dotenv()

# Ordered fallback chain of OpenRouter free high-context models
FREE_MODELS = [
    "nvidia/nemotron-3-ultra-550b-a55b:free",  # 1M context, strongest reasoning
    "nvidia/nemotron-3.5-super-vl:free",       # 1M context, strong document parsing
    "nvidia/nemotron-3.5-lightning:free",      # 1M context, fast fallback
    "openrouter/free",                         # Auto-router (up to 200K context)
]

SYSTEM_PROMPT = f"""You are a strict, factual SEBI DRHP document parser.
Extract ONLY verifiable facts from the provided DRHP excerpts.

STRICT COMPLIANCE RULES:
1. NEVER include investment advice, ratings, "apply/avoid" verdicts, target prices, or Grey Market Premium (GMP) references.
2. Every financial table row, issue structure, litigation summary, and risk factor MUST include the exact integer `source_page` from the `--- [PDF PAGE X] ---` markers.
3. All monetary figures must be in INR Crores (convert from INR Millions by dividing by 10 if the table is in millions). Use null if a figure is not present—NEVER guess or invent numbers.
4. Return ONLY valid raw JSON matching this exact schema (no markdown fences, no commentary):

{json.dumps(DRHPReport.model_json_schema(), indent=2)}
"""


def clean_json_response(raw_text: str) -> str:
    """Strip markdown ```json ... ``` fences if a free model wraps its output."""
    text = raw_text.strip()
    match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if match:
        return match.group(1)
    # Fallback: slice from first '{' to last '}'
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end != -1:
        return text[start : end + 1]
    return text


def extract_drhp_report(pdf_path: str, slug: str) -> DRHPReport:
    api_key = os.getenv("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is missing in your .env file.")

    sliced_text = slice_drhp(pdf_path)

    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=api_key,
    )

    user_prompt = (
        f"Target URL slug: '{slug}'.\n"
        "Extract the structured DRHP report from the following sliced SEBI filing:\n\n"
        f"{sliced_text}"
    )

    last_error = None
    for model_id in FREE_MODELS:
        print(f"\nTrying model: {model_id} ...")
        try:
            response = client.chat.completions.create(
                model=model_id,
                temperature=0.0,  # Deterministic extraction
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                extra_headers={
                    "HTTP-Referer": "https://github.com/drhp-lens",
                    "X-Title": "drhp-lens",
                },
            )

            raw_content = response.choices[0].message.content or ""
            cleaned_json = clean_json_response(raw_content)

            # Pydantic compliance & schema gate
            report = DRHPReport.model_validate_json(cleaned_json)
            report.extracted_at = datetime.now(timezone.utc).isoformat()
            print(f"Success with {model_id}! Passed Pydantic validation.")
            return report

        except (RateLimitError, APIError) as e:
            print(f"API error on {model_id}: {e}. Falling back to next model...")
            last_error = e
        except ValidationError as e:
            print(f"Pydantic validation failed on {model_id}:\n{e}\nFalling back...")
            last_error = e
        except Exception as e:
            print(f"Unexpected error on {model_id}: {e}. Falling back...")
            last_error = e

    raise RuntimeError(f"All free models failed. Last error: {last_error}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print('Usage: python -m pipeline.extractor "<path_to_pdf>" <slug>')
        print('Example: python -m pipeline.extractor "raw_pdfs/Acko drhp.pdf" acko-tech')
        sys.exit(1)

    pdf_file = sys.argv[1]
    ipo_slug = sys.argv[2]

    report = extract_drhp_report(pdf_file, ipo_slug)

    out_file = Path("data") / f"{ipo_slug}.json"
    out_file.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    print(f"\nSaved validated report to {out_file}")
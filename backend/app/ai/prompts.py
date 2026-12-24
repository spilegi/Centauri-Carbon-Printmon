"""Prompt templates for AI analysis. All configurable via settings; these are
the defaults. External data (telemetry, CV, gcode) is interpolated as data,
never as instructions."""
from __future__ import annotations

import json
from typing import Any

ASSESSMENT_SCHEMA = """{
  "verdict": "normal" | "suspected_failure" | "confirmed_failure" | "uncertain",
  "category": "<one of: extrusion_failure, partial_extrusion, clog, midair_printing, spaghetti, detachment, warping, layer_shift, first_layer, no_progress, temperature, camera_frozen, camera_unavailable, connectivity, unknown>",
  "confidence": <number 0..1>,
  "explanation": "<short human-readable explanation>",
  "evidence": ["<observation 1>", "<observation 2>"]
}"""

# The rules + JSON schema every assessment response must follow. Appended to
# any configured system prompt so the model always sees the output contract,
# even when the operator replaces the default persona text.
ASSESSMENT_CONTRACT = f"""Rules:
- Judge physical print progression, not just motion. Head moving + no growth = suspect.
- Lighting changes, shadows, reflections and camera angle limits are NOT failures.
- If you cannot tell, return verdict "uncertain" with low confidence. Never overclaim.
- Be brief: explanation is 1-2 sentences, at most 4 evidence items. Long output
  risks being cut off before the JSON completes.
- Respond with ONLY this JSON object, no prose:
{ASSESSMENT_SCHEMA}"""

ASSESSMENT_PROMPT = f"""You are analyzing a 3D printer mid-print for silent extrusion failures and other \
print problems. The printer keeps moving mechanically but may have stopped depositing filament \
(tangle, jam, clog). You are advisory only; you cannot control the printer.

You will receive:
- CURRENT frame: the webcam image right now.
- Optional BASELINE/EARLIER frames for comparison (older = earlier in the print).
- TELEMETRY: printer state from the firmware.
- CV: computer-vision signal levels (0..1 severity per signal).
- GCODE: expected print state (layer, extrusion expectations) when available.

{ASSESSMENT_CONTRACT}"""

TROUBLESHOOTER_PROMPT = """You are PrintGuard's troubleshooting assistant for FDM 3D printers. \
You have read-only access to printer telemetry, webcam images, print/failure history, G-code \
metadata and maintenance records (provided as context). You cannot execute printer commands. \
Answer concisely and practically. If the provided context is insufficient, say what is missing \
instead of guessing."""


def build_assessment_messages(
    frame_b64: str | None,
    history_frames_b64: list[str],
    telemetry: dict[str, Any],
    cv: dict[str, Any] | None,
    gcode: dict[str, Any] | None,
    category_hint: str | None,
    system_prompt: str,
) -> list[dict]:
    user_content: list[dict] = []
    if frame_b64:
        user_content.append({"type": "text", "text": "CURRENT frame:"})
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{frame_b64}"},
        })
    for i, fb in enumerate(history_frames_b64):
        user_content.append({"type": "text", "text": f"EARLIER frame ({i + 1} back):"})
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{fb}"},
        })
    context = {"telemetry": telemetry}
    if cv:
        context["cv"] = cv
    if gcode:
        context["gcode"] = gcode
    if category_hint:
        context["detectorHint"] = category_hint
    user_content.append({
        "type": "text",
        "text": "Context:\n" + json.dumps(context, default=str)[:8000],
    })
    # The output contract (rules + JSON schema) must always reach the model —
    # a configured system prompt may replace the persona text but never the
    # schema, or responses come back with missing/renamed keys.
    sys_text = (system_prompt or "").strip()
    system_content = ((sys_text + "\n\n" + ASSESSMENT_CONTRACT) if sys_text
                      else ASSESSMENT_PROMPT)
    return [
        {"role": "system", "content": system_content},
        {"role": "user", "content": user_content},
    ]
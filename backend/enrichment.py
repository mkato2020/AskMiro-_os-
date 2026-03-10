"""
enrichment.py — AskMiro Lead Intelligence OS
Layer 2b: AI-powered classification and enrichment.
Runs after cleaning. Adds AI business type, sub-sector, decision maker type.
"""

import logging
from typing import List

from ai_client import call_ai
from ai_prompts import (
    SYSTEM_CLASSIFIER,
    build_classification_prompt,
)
from database import (
    get_leads_for_scoring,
    update_ai_classification,
    get_lead_by_place_id,
)

logger = logging.getLogger(__name__)


def classify_lead(row: dict) -> dict:
    """
    Run AI classification on a single lead row.
    Returns dict with classification fields, or safe defaults on failure.
    """
    prompt = build_classification_prompt(
        business_name = row.get("business_name", ""),
        raw_sector    = row.get("raw_sector", ""),
        address       = row.get("address", ""),
        borough       = row.get("borough", ""),
        website       = row.get("website"),
        phone         = row.get("phone"),
        rating        = row.get("rating"),
        review_count  = row.get("review_count"),
    )

    response = call_ai(
        system_prompt = SYSTEM_CLASSIFIER,
        user_prompt   = prompt,
        prompt_type   = "classify",
        max_tokens    = 400,
    )

    data = response.as_json()
    if not data:
        logger.warning("Classification parse failed for %s — using defaults", row.get("place_id"))
        return {
            "ai_business_type":       row.get("normalized_sector", "other").title(),
            "ai_sub_sector":          row.get("normalized_sector", "other"),
            "ai_decision_maker_type": "Facilities Manager",
            "ai_is_cleaning_target":  True,
            "ai_classification_note": "Classification unavailable — using defaults.",
        }

    return {
        "ai_business_type":       data.get("business_type", ""),
        "ai_sub_sector":          data.get("sub_sector", "other"),
        "ai_decision_maker_type": data.get("decision_maker_type", ""),
        "ai_is_cleaning_target":  bool(data.get("is_cleaning_target", True)),
        "ai_classification_note": data.get("note", ""),
    }


def run_enrichment_batch(limit: int = 500, force: bool = False) -> int:
    """
    Run AI classification on unclassified leads.
    Returns count of leads processed.
    """
    import sqlite3
    from database import db_connection

    if force:
        with db_connection() as conn:
            rows = conn.execute(
                "SELECT * FROM lead_records ORDER BY priority_score DESC LIMIT ?", (limit,)
            ).fetchall()
    else:
        with db_connection() as conn:
            rows = conn.execute(
                """SELECT * FROM lead_records
                   WHERE ai_business_type IS NULL
                   ORDER BY created_at DESC LIMIT ?""",
                (limit,)
            ).fetchall()

    processed = 0
    for row in rows:
        row_dict = dict(row)
        classification = classify_lead(row_dict)
        update_ai_classification(
            place_id      = row_dict["place_id"],
            business_type = classification["ai_business_type"],
            sub_sector    = classification["ai_sub_sector"],
            dm_type       = classification["ai_decision_maker_type"],
            is_target     = classification["ai_is_cleaning_target"],
            note          = classification["ai_classification_note"],
        )
        processed += 1
        if processed % 50 == 0:
            logger.info("Enrichment progress: %d/%d", processed, len(rows))

    logger.info("Enrichment complete. %d leads classified.", processed)
    return processed

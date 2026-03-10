"""
run_cleaning.py — AskMiro Lead Intelligence OS
Promotes raw_leads → lead_records with cleaning and normalisation applied.
"""

import argparse
import logging
from datetime import datetime

from database import init_db, get_uncleaned_raw_leads, upsert_lead_record
from cleaning import clean_raw_record
from models import LeadRecord
from logger_setup import setup_logging

logger = logging.getLogger(__name__)


def main():
    parser = argparse.ArgumentParser(description="AskMiro Cleaning — raw → structured leads")
    parser.add_argument("--limit", type=int, default=5000, help="Max records to clean this run")
    args = parser.parse_args()

    setup_logging()
    init_db()

    rows = get_uncleaned_raw_leads()
    if not rows:
        logger.info("No new raw leads to clean.")
        print("✓ Nothing to clean — all raw leads already processed.")
        return

    rows = rows[:args.limit]
    logger.info("Cleaning %d raw leads…", len(rows))
    processed = 0

    for row in rows:
        cleaned = clean_raw_record(dict(row))
        lead = LeadRecord(
            place_id            = cleaned["place_id"],
            business_name       = cleaned["business_name"],
            raw_sector          = cleaned["raw_sector"],
            normalized_sector   = cleaned["normalized_sector"],
            borough             = cleaned["borough"],
            address             = cleaned["address"],
            postcode            = cleaned["postcode"],
            latitude            = cleaned["latitude"],
            longitude           = cleaned["longitude"],
            website             = cleaned["website"],
            phone               = cleaned["phone"],
            rating              = cleaned["rating"],
            review_count        = cleaned["review_count"],
            google_maps_url     = cleaned["google_maps_url"],
            source_query        = cleaned["source_query"],
            source_system       = cleaned["source_system"],
            date_collected      = datetime.fromisoformat(cleaned["date_collected"])
                                  if isinstance(cleaned["date_collected"], str)
                                  else cleaned["date_collected"],
            has_phone           = cleaned["has_phone"],
            has_website         = cleaned["has_website"],
            postcode_extracted  = cleaned["postcode_extracted"],
        )
        upsert_lead_record(lead)
        processed += 1

    logger.info("Cleaning complete. %d records promoted to lead_records.", processed)
    print(f"✓ Cleaned and promoted {processed} leads.")


if __name__ == "__main__":
    main()

"""Stage-only Training service startup: seed an unapproved editable draft, then serve Training only."""
import logging

try:
    import staging_seed_course  # idempotent insert, staging-mode guard, no publishing
except Exception:
    logging.exception("TRAINING_STAGE_SEED_FAILED")

from training_cloud import app

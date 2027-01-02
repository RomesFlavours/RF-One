"""Separate Training staging health endpoint; does not alter production or public RF-One."""
from training_staging_overlay import app

@app.get('/health')
def training_pdf_stage_health():
    return 'training staging ok', 200

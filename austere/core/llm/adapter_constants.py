"""Adapter constants shared outside their adapters.

Kept free of provider SDK imports so callers do not load an SDK whose adapter
is not selected.
"""

DEFAULT_MAX_TOKENS = 64_000
RESPONSES_OUTPUT_ITEMS_METADATA_KEY = "responses_output_items"

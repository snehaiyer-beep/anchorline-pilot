import os


def env(key, default=None, required=False):
    v = os.environ.get(key, default)
    if required and not v:
        raise RuntimeError(f"Missing env var {key}")
    return v


WINDOW_START = env("WINDOW_START", "2026-12-14")
WINDOW_END = env("WINDOW_END", "2026-12-18")
EXIT_TIME_ET = env("EXIT_TIME_ET", "15:00")        # time-limit / window-end exits start here (ET)
NO_ENTRY_AFTER_ET = env("NO_ENTRY_AFTER_ET", "15:30")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-3.5-flash")
PRICE_IN_PER_M = float(env("GEMINI_PRICE_IN_PER_M", "0.30"))    # USD per 1M input tokens (estimate)
PRICE_OUT_PER_M = float(env("GEMINI_PRICE_OUT_PER_M", "2.50"))  # USD per 1M output tokens (estimate)
MAX_LLM_ITEMS = int(env("MAX_LLM_ITEMS", "8"))      # candidates per LLM call
SNIPPET_CHARS = int(env("SNIPPET_CHARS", "240"))
REQUIRE_AUTH = env("REQUIRE_AUTH", "lenient")       # strict | lenient | off  (SPF/DKIM/DMARC on override mail)

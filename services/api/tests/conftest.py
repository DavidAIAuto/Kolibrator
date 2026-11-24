import os

# Deterministic, full-length test secret (never used outside tests).
os.environ.setdefault("JWT_SECRET_KEY", "test-only-" + "0" * 54)
os.environ.setdefault("ENVIRONMENT", "test")

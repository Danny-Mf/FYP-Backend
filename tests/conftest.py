import os

# Lets the tests load the app before .env exists.
os.environ.setdefault(
    "DATABASE_URL", "postgresql+psycopg://test:test@localhost:1/test"
)

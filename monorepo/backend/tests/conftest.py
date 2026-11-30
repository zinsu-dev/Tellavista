import os

os.environ.setdefault("SKIP_ENV_FILE", "1")
os.environ.setdefault("DATABASE_URL", "sqlite:///./test.db")

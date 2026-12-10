import os
import tempfile

# Settings are read at import time, so point them at throwaway places first.
os.environ["INSTERN_DB"] = ":memory:"
os.environ["INSTERN_CV_DIR"] = tempfile.mkdtemp(prefix="instern-cv-")
os.environ["INSTERN_FAKE_LLM"] = "1"
os.environ["INSTERN_REVIEW_MODE"] = "1"
os.environ.pop("WHATSAPP_TOKEN", None)

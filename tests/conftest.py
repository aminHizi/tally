import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
# Never the real folder, the real keys or the real settings of whoever runs the tests.
os.environ["TALLY_HOME"] = tempfile.mkdtemp(prefix="tally-test-")
os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"

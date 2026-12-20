"""Compatibility entry point for Linux. Use the same deployment path as deploy.sh."""
import os
import sys
from pathlib import Path

if __name__ == "__main__":
    os.execvp("bash", ["bash", str(Path(__file__).resolve().with_name("deploy.sh")), *sys.argv[1:]])

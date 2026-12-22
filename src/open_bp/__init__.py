"""Draft evaluation engine and desktop assistant."""

import os

# Avoid Windows OpenBLAS thread-pool spinlock on small portrait-matching matmuls.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")

__version__ = "0.1.0"

__all__ = ["__version__"]

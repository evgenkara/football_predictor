"""Frozen production inference core for Magicscore 1X2 v0.9.1."""

from .constants import MODEL_VERSION
from .predictor import MagicscoreV091Predictor

__all__ = ["MODEL_VERSION", "MagicscoreV091Predictor"]

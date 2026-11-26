"""Batch processing of long texts: split into parts that fit the model, process each
part through the Model Gateway in the background, and join (or merge) the results."""

from .manager import BatchManager
from .models import (
    TEXT_MAX_CHARS,
    BatchConflictError,
    BatchJob,
    BatchNotFoundError,
    BatchPage,
    BatchStatus,
    BatchSummary,
    CreateBatch,
)
from .store import BatchStore
from .text import split_text

__all__ = [
    "TEXT_MAX_CHARS",
    "BatchConflictError",
    "BatchJob",
    "BatchManager",
    "BatchNotFoundError",
    "BatchPage",
    "BatchStatus",
    "BatchStore",
    "BatchSummary",
    "CreateBatch",
    "split_text",
]

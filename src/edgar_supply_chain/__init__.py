"""Major customers and suppliers of US public companies, from their SEC annual reports."""
from .fetch import Session, company
from .parse import PARSER_VERSION

__all__ = ["Session", "company", "PARSER_VERSION"]
__version__ = "1.0.0"
